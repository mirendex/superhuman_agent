import os
import json
import pendulum
from openai import AsyncOpenAI
from loguru import logger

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
from src.tools.health_tools import get_health_data_tool
from src.database.memory import AgentMemory

TOOLS_SCHEMA = [
    {"type": "function", "function": {"name": "list_calendar_events", "description": "ШАГ 1. Получить расписание.", "parameters": {"type": "object", "properties": {"date": {"type": "string"}, "days": {"type": "integer", "default": 7}}, "required": ["date"]}}},
    {"type": "function", "function": {"name": "create_strategy", "description": "СТРАТЕГИЯ: Создать Roadmap.", "parameters": {"type": "object", "properties": {"goal": {"type": "string"}}, "required": ["goal"]}}},
    {"type": "function", "function": {"name": "save_strategy", "description": "СТРАТЕГИЯ: Сохранить план.", "parameters": {"type": "object", "properties": {"goal_name": {"type": "string"}}, "required": ["goal_name"]}}},
    {"type": "function", "function": {"name": "get_my_goals", "description": "Посмотреть цели.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "create_calendar_event", "description": "ТАКТИКА: Создать событие.", "parameters": {"type": "object", "properties": {"summary": {"type": "string"}, "start_time": {"type": "string"}, "duration_minutes": {"type": "integer"}, "color_category": {"type": "string", "enum": ["work", "health", "english", "study", "rest", "sleep"]}}, "required": ["summary", "start_time", "duration_minutes", "color_category"]}}},
    {"type": "function", "function": {"name": "update_calendar_event", "description": "ТАКТИКА: Изменить событие.", "parameters": {"type": "object", "properties": {"event_id": {"type": "string"}, "start_time": {"type": "string"}, "duration_minutes": {"type": "integer"}, "summary": {"type": "string"}}, "required": ["event_id"]}}},
    {"type": "function", "function": {"name": "delete_calendar_event", "description": "Удалить событие.", "parameters": {"type": "object", "properties": {"event_id": {"type": "string"}}, "required": ["event_id"]}}},
    {"type": "function", "function": {"name": "get_health_data", "description": "ЗДОРОВЬЕ.", "parameters": {"type": "object", "properties": {"metric_type": {"type": "string"}, "date": {"type": "string"}}, "required": ["metric_type", "date"]}}}
]

class LifeOSAgent:
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Moscow")
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        self.model = "google/gemini-3-flash-preview" 
        self.memory = AgentMemory()

    def _get_system_message(self):
        now = pendulum.now(self.user_tz)
        return {
            "role": "system",
            "content": f"""
            Ты — LifeOS. СЕЙЧАС: {now.to_datetime_string()} ({now.format('dddd')}).
            
            ОЧЕНЬ ВАЖНО: ФОРМАТИРОВАНИЕ TELEGRAM HTML
            Ты работаешь в Telegram. Он поддерживает ОЧЕНЬ мало тегов.
            
            ✅ РАЗРЕШЕНО (используй это):
            - Жирный: <b>Текст</b>
            - Курсив: <i>Текст</i>
            - Код: <code>Текст</code>
            - Списки: используй эмодзи (🔹, 🔸, 1️⃣, ▫️) и переносы строк.
            - Заголовки: используй <b>БОЛЬШИЕ БУКВЫ И ЖИРНЫЙ</b> (например: <b>🗓 ПЛАН НА ДЕНЬ:</b>).
            
            ❌ СТРОГО ЗАПРЕЩЕНО (сломает бота):
            - Markdown символы: **text**, *text*, [text](link).
            - HTML заголовки: <h1>, <h2>, <h3>.
            - HTML списки: <ul>, <ol>, <li>.
            - Другие теги: <p>, <div>, <br>.
            
            == ТВОЯ ЛОГИКА ==
            1. **Стратегия**: Большие цели -> `create_strategy` -> покажи -> `save_strategy`.
            2. **Тактика**: `list_calendar_events` -> `Calendar`.
            3. **Режим дня**: Утро (до 10:00) — сон. Пик: 11:00-19:00.
            4. **Здоровье**: Мало сна -> меньше задач.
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
                    model=self.model,
                    messages=messages,
                    tools=TOOLS_SCHEMA,
                    tool_choice="auto"
                )
            except Exception as e:
                logger.error(f"API Error: {e}")
                return f"⚠️ Ошибка: {e}"

            ai_msg = response.choices[0].message
            ai_msg_dict = ai_msg.model_dump(exclude_none=True)
            self.memory.add_message(ai_msg_dict)
            messages.append(ai_msg_dict)

            if not ai_msg.tool_calls:
                return ai_msg.content

            for tool_call in ai_msg.tool_calls:
                fn_name = tool_call.function.name
                args = json.loads(tool_call.function.arguments)
                logger.info(f"🛠 Tool: {fn_name} | {args}")

                result_str = ""
                try:
                    if fn_name == "list_calendar_events":
                        if "days" not in args: args["days"] = 7
                        result_str = list_calendar_events_tool(args)
                    elif fn_name == "create_strategy":
                        result_str = str(create_strategy_tool(args))
                    elif fn_name == "save_strategy":
                        result_str = str(save_strategy_tool(args))
                    elif fn_name == "get_my_goals":
                        result_str = str(get_my_goals_tool(args))
                    elif fn_name == "create_calendar_event":
                        cat = args.get("color_category", "work")
                        planned = args.get("duration_minutes", 60)
                        adaptive = self.memory.get_adaptive_duration(cat, planned)
                        note = ""
                        if adaptive != planned:
                            args["duration_minutes"] = adaptive
                            note = f"(Авто-коррекция: {planned}->{adaptive} мин). "
                        res = create_calendar_event_tool(args)
                        self.memory.log_task(args["summary"], cat, adaptive)
                        result_str = note + str(res)
                    elif fn_name == "update_calendar_event":
                        result_str = str(update_calendar_event_tool(args))
                    elif fn_name == "delete_calendar_event":
                        result_str = str(delete_calendar_event_tool(args))
                    elif fn_name == "get_health_data":
                        result_str = str(get_health_data_tool(args))
                except Exception as e:
                    result_str = f"Error: {e}"

                tool_msg = {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": fn_name,
                    "content": result_str
                }
                self.memory.add_message(tool_msg)
                messages.append(tool_msg)
        
        return "Лимит шагов исчерпан."