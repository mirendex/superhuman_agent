import os
import json
import re
import pendulum
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from loguru import logger
from typing import Literal
from pydantic import BaseModel, Field
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.agents.health_coach import HealthCoachAgent
from src.agents.strategist import StrategistAgent
from src.tools.calendar_tools import (
    list_calendar_events_tool, 
    create_calendar_event_tool, 
    find_calendar_slots_tool,
    update_calendar_event_tool,
    delete_calendar_event_tool,
    GoogleCalendarManager
)
from src.tools.profile_tools import update_user_profile_tool, save_user_fact_tool
from src.database.memory import AgentMemory
from src.tools.health_tools import GoogleFitManager

IDLE_TOOLS = [
    {
        "type": "function", 
        "function": {
            "name": "list_calendar_events", 
            "description": "Посмотреть список событий (чтобы найти ID для удаления/правки или проверить занятость).", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD"}, 
                    "days": {"type": "integer", "default": 7}
                }, 
                "required": ["date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "find_calendar_slots", 
            "description": "Найти свободные окна. ИСПОЛЬЗУЙ ПЕРВЫМ ШАГОМ, если не указано точное время.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "date": {"type": "string"}, 
                    "duration_minutes": {"type": "integer"},
                    "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"]}
                }, 
                "required": ["date", "duration_minutes"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "create_calendar_event", 
            "description": "Создать событие. Используй ПОСЛЕ того, как нашел свободный слот или если время указано точно.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "summary": {"type": "string"}, 
                    "start_time": {"type": "string", "description": "ISO: YYYY-MM-DDTHH:MM:SS"}, 
                    "duration_minutes": {"type": "integer"},
                    "color_category": {"type": "string", "description": "work, english, college, rest, chores, banana, sleep, transport"}
                }, 
                "required": ["summary", "start_time", "duration_minutes", "color_category"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "update_calendar_event", 
            "description": "Изменить событие. Нужен event_id из list_events.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "event_id": {"type": "string"},
                    "summary": {"type": "string"},
                    "start_time": {"type": "string"},
                    "duration_minutes": {"type": "integer"},
                    "color_category": {"type": "string"}
                }, 
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "delete_calendar_event", 
            "description": "Удалить событие. Нужен event_id из list_events.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "event_id": {"type": "string"}
                }, 
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "save_user_fact", 
            "description": "Запомнить факт о пользователе.", 
            "parameters": {
                "type": "object", 
                "properties": {"fact": {"type": "string"}}, 
                "required": ["fact"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "consult_health_specialist", 
            "description": "Спросить Health Coach.", 
            "parameters": {
                "type": "object", 
                "properties": {"query": {"type": "string"}}, 
                "required": ["query"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "perform_weekly_review_tool", 
            "description": "Запустить ревью недели.", 
            "parameters": {"type": "object", "properties": {}}
        }
    }
]

class LifeOSAgent:
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.model = "google/gemini-3-flash-preview"
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        self.memory = AgentMemory()
        self.calendar_manager = GoogleCalendarManager()
        self.health_coach = HealthCoachAgent()
        self.strategist = StrategistAgent()

    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)), 
        stop=stop_after_attempt(3), 
        wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    async def _safe_api_call(self, **kwargs):
        return await self.client.chat.completions.create(**kwargs)

    async def _classify_intent(self, user_text: str) -> str:
        try:
            resp = await self._safe_api_call(
                model=self.model,
                messages=[{
                    "role": "system", 
                    "content": "Определи интент: NEW_GOAL (новая цель), COMMAND (задача/календарь), CHAT (разговор). JSON: {intent: '...'}"
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except Exception:
            return "CHAT"

    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        profile = self.memory.get_profile_str()
        goals = self.memory.get_active_goals_context()
        try:
            today_ev = self.calendar_manager.list_events(now.to_date_string(), days=1)
        except: today_ev = "Нет данных."
        return f"📅 {now.to_datetime_string()} | TZ: {self.user_tz}\n{profile}\n{goals}\n📆 Сегодня: {today_ev}"

    async def run(self, user_text: str):
        if user_text.strip() == "/reset":
            self.memory.clear_history()
            return "🧹 Контекст сброшен."
        
        if user_text.startswith("SYSTEM_EVENT:"):
            return await self._handle_chat_mode(user_text)

        current_phase = self.memory.get_planning_phase()
        if current_phase != "IDLE":
            return self._sanitize_html(await self.strategist.run_conversation(user_text))

        intent = await self._classify_intent(user_text)
        if intent == "NEW_GOAL":
            self.memory.set_planning_phase("PHASE_0_INTERVIEW")
            return self._sanitize_html(await self.strategist.run_conversation(user_text))
            
        return await self._handle_chat_mode(user_text)

    async def _handle_chat_mode(self, user_text: str) -> str:
        context_str = await self._construct_context()
        
        system_prompt = f"""
        Ты — LifeOS Assistant.
        
        АЛГОРИТМ РАБОТЫ (Multi-step):
        1. **Создание:**
           - Если время НЕ указано -> `find_calendar_slots`.
           - Получив слоты -> ОБЯЗАТЕЛЬНО вызови `create_calendar_event` на лучший слот.
        
        2. **Категории и Цвета (СТРОГО):**
           - 'work' (Черника): Работа, IT, Hard skills.
           - 'english' (Виноград): Английский.
           - 'college' (Стандартный/Павлин): Учеба, ВУЗ.
           - 'rest' (Шалфей): Отдых, развлечения.
           - 'chores' (Фламинго): Быт, врачи, магазины, поздравления.
           - 'banana' (Банан): Утро, еда.
           - 'transport' (Графит): Дорога.
           - 'sleep' (Лаванда): Сон.
        
        3. **Удаление/Правка:**
           - Сначала `list_calendar_events` (найти ID).
           - Потом `delete_calendar_event` или `update_calendar_event`.
        
        {context_str}
        """

        messages = [
            {"role": "system", "content": system_prompt},
        ] + self.memory.get_recent_history(10) + [{"role": "user", "content": user_text}]

        # --- ЦИКЛ ОБРАБОТКИ ИНСТРУМЕНТОВ (Chain of Thought) ---
        MAX_TURNS = 5
        turn_count = 0
        
        while turn_count < MAX_TURNS:
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=IDLE_TOOLS, tool_choice="auto"
                )
            except Exception as e: 
                return f"⚠️ Ошибка API: {e}"

            ai_msg = response.choices[0].message
            
            # Если инструментов нет — это финальный ответ, выходим из цикла
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Готово."
                self.memory.add_message({"role": "assistant", "content": content})
                return self._sanitize_html(content)

            # Если есть инструменты — выполняем их
            messages.append(ai_msg)
            
            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name
                args = json.loads(tool.function.arguments)
                logger.info(f"🔧 Turn {turn_count+1}: {fn_name} args={args}")
                
                try:
                    if fn_name == "list_calendar_events": res = list_calendar_events_tool(args)
                    elif fn_name == "find_calendar_slots": res = find_calendar_slots_tool(args)
                    elif fn_name == "create_calendar_event": res = str(create_calendar_event_tool(args))
                    elif fn_name == "update_calendar_event": res = str(update_calendar_event_tool(args))
                    elif fn_name == "delete_calendar_event": res = str(delete_calendar_event_tool(args))
                    elif fn_name == "save_user_fact": res = self.memory.save_fact(args['fact'])
                    elif fn_name == "consult_health_specialist": res = await self.health_coach.run_consultation(args.get("query"), "")
                    elif fn_name == "perform_weekly_review_tool": res = "Ревью запущено..."
                    else: res = "Инструмент не найден"
                except Exception as e: 
                    res = f"Ошибка выполнения {fn_name}: {e}"
                
                # Добавляем результат в историю для следующего шага
                messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
            
            turn_count += 1
            
        return "⚠️ Превышен лимит шагов (Too many tool calls)."

    def _sanitize_html(self, text: str) -> str:
        if not text: return ""
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'^\s*[\*\-]\s+', '• ', text, flags=re.MULTILINE)
        return text.strip()