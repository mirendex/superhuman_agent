import os
import pendulum
from google import genai
from google.genai import types
from loguru import logger
from src.tools.calendar_tools import create_calendar_event_tool, list_calendar_events_tool, CalendarEventSchema, GetEventsSchema
from src.tools.planning_tools import decompose_goal_tool, DecomposeGoalSchema
from src.tools.health_tools import get_health_data_tool, HealthQuerySchema

USER_TIMEZONE = os.getenv("USER_TIMEZONE", "Europe/Moscow")

class LifeOSAgent:
    def __init__(self):
        self.client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
        self.model = "gemini-2.5-flash"  # Используем легкую версию модели для снижения затрат
        self.chat_history = []
        
        # Конфигурация инструментов (схемы теперь совпадают с Pydantic)
        self.tools_config = [{"function_declarations": [
            {
                "name": "list_calendar_events",
                "description": "ШАГ 1. Получить расписание, чтобы найти свободное время.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": GetEventsSchema.model_json_schema()["properties"],
                    "required": ["date"] # Теперь это совпадает с CalendarTools
                }
            },
            {
                "name": "decompose_goal",
                "description": "ШАГ 2. Если цель большая, разбить её на подзадачи с помощью Стратега.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": DecomposeGoalSchema.model_json_schema()["properties"],
                    "required": ["goal"]
                }
            },
            {
                "name": "create_calendar_event",
                "description": "ШАГ 3. Поставить задачу в календарь в СВОБОДНОЕ время.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": CalendarEventSchema.model_json_schema()["properties"],
                    "required": ["summary", "start_time", "duration_minutes", "color_category"]
                }
            },
            {
                "name": "get_health_data",
                "description": "Узнать про сон или шаги.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": HealthQuerySchema.model_json_schema()["properties"],
                    "required": ["metric_type", "date"]
                }
            }
        ]}]

    def _get_system_prompt(self) -> str:
        now = pendulum.now(USER_TIMEZONE)
        return f"""
        Ты — LifeOS, элитный AI-ассистент продуктивности.
        СЕЙЧАС: {now.to_datetime_string()} ({now.format('dddd')}). Таймзона: {USER_TIMEZONE}.

        ТВОЙ АЛГОРИТМ РАБОТЫ (СТРОГО):
        1. Если пользователь хочет что-то сделать -> СНАЧАЛА проверь календарь (`list_calendar_events`), чтобы не ставить на занятое время.
        2. Если это глобальная цель -> вызови `decompose_goal` чтобы получить список шагов.
        3. Когда есть план и ты видишь свободное место -> вызывай `create_calendar_event` для каждого шага. 
           НЕ СПРАШИВАЙ разрешения на каждый чих, если тебе дали задание "распланируй". Действуй проактивно.
        
        ПРАВИЛА ЗДОРОВЬЯ:
        - Не ставь задачи на время сна (обычно 23:00 - 07:00).
        - Между задачами оставляй 10-15 мин буфера.
        - Цвета: Работа=work(синий), Спорт=health(зеленый), Учеба=english(фиолетовый).

        Отвечай кратко и по делу. В конце покажи самари того, что сделано.
        """

    def process_request(self, user_query: str):
        # Добавляем сообщение пользователя
        self.chat_history.append(types.Content(role="user", parts=[types.Part(text=user_query)]))
        
        max_turns = 15 # Увеличили кол-во ходов для сложных планов
        turn = 0
        final_response_text = ""

        logger.info(f"User Query: {user_query}")

        while turn < max_turns:
            turn += 1
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=self.chat_history,
                    config=types.GenerateContentConfig(
                        system_instruction=self._get_system_prompt(),
                        tools=self.tools_config,
                        temperature=0.3 # Меньше креатива, больше четкости
                    )
                )
            except Exception as e:
                return f"API Error: {e}"

            model_content = response.candidates[0].content
            self.chat_history.append(model_content) # Сохраняем ход модели в историю

            # Если модель просто ответила текстом (без вызова функций)
            if not model_content.parts or not any(p.function_call for p in model_content.parts):
                final_response_text = model_content.parts[0].text
                break

            # Обработка вызова функций
            function_responses = []
            for part in model_content.parts:
                if part.function_call:
                    fc = part.function_call
                    args = {k: v for k, v in fc.args.items()}
                    logger.info(f"🤖 Tool Call: {fc.name} | Args: {args}")

                    tool_result = {}
                    try:
                        if fc.name == "list_calendar_events":
                            tool_result = list_calendar_events_tool(args)
                        elif fc.name == "create_calendar_event":
                            tool_result = create_calendar_event_tool(args)
                        elif fc.name == "decompose_goal":
                            tool_result = decompose_goal_tool(args)
                        elif fc.name == "get_health_data":
                            tool_result = get_health_data_tool(args)
                    except Exception as e:
                        tool_result = {"error": str(e)}

                    # Важно: Формируем ответ от инструмента
                    function_responses.append(
                        types.Part.from_function_response(
                            name=fc.name,
                            response={"result": tool_result}
                        )
                    )

            # Отправляем результаты инструментов обратно модели
            if function_responses:
                self.chat_history.append(types.Content(role="user", parts=function_responses))

        return final_response_text