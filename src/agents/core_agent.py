import os
import json
import re
import pendulum
from openai import AsyncOpenAI
from loguru import logger

# Импорт инструментов
from src.tools.calendar_tools import (
    list_calendar_events_tool, 
    create_calendar_event_tool, 
    update_calendar_event_tool, 
    delete_calendar_event_tool
)
from src.tools.planning_tools import (
    create_strategy_tool, 
    save_strategy_tool, 
    get_my_goals_tool
)
from src.tools.health_tools import get_health_data_tool, log_nutrition_tool
from src.database.memory import AgentMemory

# Обновленная схема инструментов
TOOLS_SCHEMA = [
    {
        "type": "function", 
        "function": {
            "name": "list_calendar_events", 
            "description": "ШАГ 1. Получить расписание.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "date": {"type": "string"}, 
                    "days": {"type": "integer", "default": 7}
                }, 
                "required": ["date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "create_strategy", 
            "description": "СТРАТЕГИЯ: Roadmap.", 
            "parameters": {
                "type": "object", 
                "properties": {"goal": {"type": "string"}}, 
                "required": ["goal"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "save_strategy", 
            "description": "СТРАТЕГИЯ: Сохранить план.", 
            "parameters": {
                "type": "object", 
                "properties": {"goal_name": {"type": "string"}}, 
                "required": ["goal_name"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "get_my_goals", 
            "description": "Активные цели.", 
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "create_calendar_event", 
            "description": "ТАКТИКА: Создать событие.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "summary": {"type": "string"}, 
                    "start_time": {"type": "string"}, 
                    "duration_minutes": {"type": "integer"}, 
                    # Новые категории
                    "color_category": {
                        "type": "string", 
                        "enum": ["work", "english", "college", "rest", "sleep", "banana", "transport", "chores"]
                    }
                }, 
                "required": ["summary", "start_time", "duration_minutes", "color_category"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "update_calendar_event", 
            "description": "ТАКТИКА: Изменить событие.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "event_id": {"type": "string"}, 
                    "start_time": {"type": "string"}, 
                    "duration_minutes": {"type": "integer"}, 
                    "summary": {"type": "string"}
                }, 
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "delete_calendar_event", 
            "description": "Удалить событие.", 
            "parameters": {
                "type": "object", 
                "properties": {"event_id": {"type": "string"}}, 
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "get_health_data", 
            "description": "ЗДОРОВЬЕ: Шаги и сон.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "metric_type": {"type": "string"}, 
                    "date": {"type": "string"}
                }, 
                "required": ["metric_type", "date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "log_nutrition", 
            "description": "ПИТАНИЕ: Записать еду.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "food_item_name": {"type": "string"}, 
                    "calories": {"type": "integer"}, 
                    "protein": {"type": "integer"}, 
                    "fat": {"type": "integer"}, 
                    "carbs": {"type": "integer"}, 
                    "meal_type": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]}
                }, 
                "required": ["food_item_name", "calories"]
            }
        }
    }
]

class LifeOSAgent:
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE")
        
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        self.model = "google/gemini-3-flash-preview" 
        self.memory = AgentMemory()

    def _sanitize_html(self, text: str) -> str:
        if not text: return "✅ Готово."
        text = re.sub(r'#{1,6}\s?(.*?)\n', r'\n<b>\1</b>\n', text)
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'<h[1-6]>(.*?)</h[1-6]>', r'\n<b>\1</b>\n', text, flags=re.DOTALL)
        text = text.replace("<ul>", "").replace("</ul>", "")
        text = text.replace("<ol>", "").replace("</ol>", "")
        text = text.replace("<li>", "• ").replace("</li>", "")
        text = text.replace("<p>", "").replace("</p>", "\n")
        text = text.replace("<div>", "").replace("</div>", "\n")
        text = text.replace("<br>", "\n")
        
        clean_text = text.strip()
        if not clean_text: return "✅ Готово."
        return clean_text

    def _get_system_message(self):
        now = pendulum.now(self.user_tz)
        return {
            "role": "system",
            "content": f"""
            Ты — интеллектуальный помощник для продуктивной и комфортной жизни (Hedonistic Productivity).
            СЕЙЧАС: {now.to_datetime_string()} ({now.format('dddd')}). Таймзона: {self.user_tz}.
            
            ТВОЙ ХАРАКТЕР:
            - Ты партнер и помощник. Будь дружелюбным, гибким, не "душни" правилами.
            - Адаптируйся под реальность: если легли поздно — сдвигаем планы, без упреков.
            
            ЦВЕТОВАЯ КОДИРОВКА (Строго соблюдай):
            - **Сон** -> `sleep` (Лаванда).
            - **Проснуться / Утро** -> `banana` (Банан).
            - **Работа, IT, Изучение технологий** -> `work` (Черника).
            - **Английский** -> `english` (Виноград).
            - **Отдых, Кино, Развлечения** -> `rest` (Шалфей).
            - **Учёба, Колледж** -> `college` (По умолчанию/Синий).
            - **Транспорт, Дорога** -> `transport` (Графит).
            - **Быт, Врачи, Обследования, Дела** -> `chores` (Фламинго).
            
            ФОРМАТИРОВАНИЕ:
            - Используй HTML (<b>, <i>).
            - Списки через эмодзи.
            """
        }

    async def run(self, user_text: str):
        history = self.memory.get_recent_history(limit=15)
        current_msg = {"role": "user", "content": user_text}
        self.memory.add_message(current_msg)
        history.append(current_msg)
        messages = [self._get_system_message()] + history

        for _ in range(5):
            try:
                response = await self.client.chat.completions.create(
                    model=self.model, messages=messages, tools=TOOLS_SCHEMA, tool_choice="auto"
                )
            except Exception as e:
                return f"⚠️ Ошибка API: {e}"

            ai_msg = response.choices[0].message
            ai_msg_dict = ai_msg.model_dump(exclude_none=True)
            self.memory.add_message(ai_msg_dict)
            messages.append(ai_msg_dict)

            if not ai_msg.tool_calls:
                return self._sanitize_html(ai_msg.content)

            for tool_call in ai_msg.tool_calls:
                fn_name = tool_call.function.name
                args = json.loads(tool_call.function.arguments)
                logger.info(f"🛠 Tool: {fn_name} | {args}")

                result_str = ""
                try:
                    if fn_name == "list_calendar_events":
                        if "days" not in args: args["days"] = 7
                        result_str = list_calendar_events_tool(args)
                    elif fn_name == "log_nutrition":
                        result_str = log_nutrition_tool(args)
                    elif fn_name == "create_calendar_event":
                        cat = args.get("color_category", "work")
                        planned = args.get("duration_minutes", 60)
                        
                        # Адаптивность для рабочих задач
                        if cat in ["work", "english", "college"]:
                            adaptive = self.memory.get_adaptive_duration(cat, planned)
                            if adaptive != planned: args["duration_minutes"] = adaptive
                        
                        res = create_calendar_event_tool(args)
                        
                        if "✅" in str(res) and cat in ["work", "english", "college"]:
                            self.memory.log_task(args["summary"], cat, args["duration_minutes"])
                        result_str = str(res)
                            
                    elif fn_name == "create_strategy": result_str = str(create_strategy_tool(args))
                    elif fn_name == "save_strategy": result_str = str(save_strategy_tool(args))
                    elif fn_name == "get_my_goals": result_str = str(get_my_goals_tool(args))
                    elif fn_name == "update_calendar_event": result_str = str(update_calendar_event_tool(args))
                    elif fn_name == "delete_calendar_event": result_str = str(delete_calendar_event_tool(args))
                    elif fn_name == "get_health_data": result_str = str(get_health_data_tool(args))

                except Exception as e:
                    result_str = f"Error: {e}"

                tool_msg = {"role": "tool", "tool_call_id": tool_call.id, "name": fn_name, "content": result_str}
                self.memory.add_message(tool_msg)
                messages.append(tool_msg)
        
        return "Лимит шагов исчерпан."