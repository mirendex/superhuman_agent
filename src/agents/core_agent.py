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
from src.tools.calendar_tools import GoogleCalendarManager, list_calendar_events_tool, create_calendar_event_tool
from src.tools.profile_tools import update_user_profile_tool, save_user_fact_tool
from src.database.memory import AgentMemory
from src.tools.health_tools import GoogleFitManager

IDLE_TOOLS = [
    {"type": "function", "function": {"name": "list_calendar_events", "description": "Посмотреть календарь", "parameters": {"type": "object", "properties": {"date": {"type": "string"}}, "required": ["date"]}}},
    {"type": "function", "function": {"name": "create_calendar_event", "description": "Создать задачу", "parameters": {"type": "object", "properties": {"summary": {"type": "string"}, "start_time": {"type": "string"}, "duration_minutes": {"type": "integer"}}, "required": ["summary", "start_time", "duration_minutes"]}}},
    {"type": "function", "function": {"name": "save_user_fact", "description": "Запомнить факт", "parameters": {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}}},
    {"type": "function", "function": {"name": "consult_health_specialist", "description": "Вопрос врачу", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "perform_weekly_review_tool", "description": "Провести ревью недели", "parameters": {"type": "object", "properties": {}}}},
]

class IntentRouter(BaseModel):
    intent: Literal["CHAT", "COMMAND", "NEW_GOAL"] = Field(..., description="Тип сообщения")
    confidence: float

class LifeOSAgent:
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        # Используем чуть более стабильную модель, если 3-ка падает. 
        # Можно заменить на "google/gemini-2.0-flash-exp" если проблемы продолжатся.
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

    # --- RETRY DECORATOR ---
    # Повторяем запрос 3 раза с экспоненциальной задержкой (1с, 2с, 4с) при ошибках сети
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
                    "content": (
                        "Ты Классификатор. Определи интент:\n"
                        "1. NEW_GOAL: Новая большая цель ('Хочу переехать', 'Новая цель').\n"
                        "2. COMMAND: Команда ('Запиши', 'Поставь встречу').\n"
                        "3. CHAT: Разговор.\n"
                        "JSON: {intent: '...', confidence: 0.9}"
                    )
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except Exception as e:
            logger.warning(f"Router Fail: {e}")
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
        # 0. HARDCODED COMMANDS (Мгновенный ответ)
        if user_text.strip() == "/reset":
            self.memory.clear_history()
            return "🧹 Контекст сброшен. Я готов к новой задаче."
        
        if user_text.startswith("SYSTEM_EVENT:"):
            if "Morning" in user_text: return await self._handle_chat_mode(user_text)
            if "Review" in user_text: return await self._handle_chat_mode(user_text)

        # 1. Проверка текущей фазы
        current_phase = self.memory.get_planning_phase()
        if current_phase != "IDLE":
            raw_response = await self.strategist.run_conversation(user_text)
            return self._sanitize_html(raw_response)

        # 2. Роутер
        intent = await self._classify_intent(user_text)
        logger.info(f"Router Decision: {intent} for '{user_text}'")

        if intent == "NEW_GOAL":
            self.memory.set_planning_phase("PHASE_0_INTERVIEW")
            raw_response = await self.strategist.run_conversation(user_text)
            return self._sanitize_html(raw_response)
            
        return await self._handle_chat_mode(user_text)

    async def _handle_chat_mode(self, user_text: str) -> str:
        context_str = await self._construct_context()
        messages = [
            {"role": "system", "content": f"Ты — LifeOS Assistant.\n{context_str}"},
        ] + self.memory.get_recent_history(10) + [{"role": "user", "content": user_text}]

        try:
            response = await self._safe_api_call(
                model=self.model, messages=messages, tools=IDLE_TOOLS, tool_choice="auto"
            )
        except Exception as e: 
            return f"⚠️ Ошибка сети (OpenRouter): {e}. Попробуй еще раз через минуту."

        ai_msg = response.choices[0].message
        if ai_msg.content:
            self.memory.add_message({"role": "assistant", "content": ai_msg.content})

        if not ai_msg.tool_calls:
            return self._sanitize_html(ai_msg.content)

        # Выполнение инструментов
        for tool in ai_msg.tool_calls:
            fn_name = tool.function.name
            args = json.loads(tool.function.arguments)
            res = ""
            try:
                if fn_name == "list_calendar_events": res = list_calendar_events_tool(args)
                elif fn_name == "create_calendar_event": res = str(create_calendar_event_tool(args))
                elif fn_name == "save_user_fact": res = self.memory.save_fact(args['fact'])
                elif fn_name == "consult_health_specialist": res = await self.health_coach.run_consultation(args.get("query"), "")
                elif fn_name == "perform_weekly_review_tool": 
                    current_plan = self.memory.get_active_goals_context()
                    cal_data = list_calendar_events_tool({"date": pendulum.now().subtract(days=7).to_date_string(), "days": 7})
                    
                    fit = GoogleFitManager()
                    steps = fit.get_avg_steps(7)
                    sleep = fit.get_avg_sleep(7)
                    health_summary = f"Шаги: {steps}, Сон: {sleep}"
                    
                    review = await self.strategist.perform_weekly_review(current_plan, cal_data, health_summary)
                    
                    if review:
                        res = f"📊 <b>Weekly Review</b>\n\nПрогресс: {review.completion_percentage}%\nИтог: {review.summary}\nWins: {review.key_wins}\nBlockers: {review.blockers}"
                    else:
                        res = "⚠️ Не удалось сформировать отчет."
                else: res = "Tool not found"
            except Exception as e: res = f"Error: {e}"
            
            return self._sanitize_html(f"🛠 <b>{fn_name}</b>:\n{res}")
        return "..."

    def _sanitize_html(self, text: str) -> str:
        if not text: return ""
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'__(.*?)__', r'<b>\1</b>', text)
        text = re.sub(r'^\s*[\*\-]\s+', '• ', text, flags=re.MULTILINE)
        text = re.sub(r'(?<!\*)\*(?!\s)(.*?)(?<!\s)\*(?!\*)', r'<i>\1</i>', text)
        text = re.sub(r'`(.*?)`', r'<code>\1</code>', text)
        return text.strip()