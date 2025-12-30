import os
import pendulum
from google import genai
from google.genai import types
from loguru import logger
from src.tools.calendar_tools import create_calendar_event_tool, list_calendar_events_tool, CalendarEventSchema, GetEventsSchema
from src.tools.planning_tools import decompose_goal_tool, DecomposeGoalSchema
from src.tools.health_tools import get_health_data_tool, HealthQuerySchema

USER_TIMEZONE = os.getenv("USER_TIMEZONE", "UTC")

class LifeOSAgent:
    def __init__(self):
        self.client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
        self.model = "gemini-2.5-flash"
        self.chat_history = []
        
        self.tools_config = [{"function_declarations": [
            {
                "name": "create_calendar_event",
                "description": "Записать задачу. Делай это ТОЛЬКО после list_calendar_events.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": CalendarEventSchema.model_json_schema()["properties"],
                    "required": list(CalendarEventSchema.model_fields.keys())
                }
            },
            {
                "name": "list_calendar_events",
                "description": "Проверить занятость и наличие праздников/событий на дату.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": GetEventsSchema.model_json_schema()["properties"],
                    "required": ["date"]
                }
            },
            {
                "name": "decompose_goal",
                "description": "Разбить цель на мелкие шаги.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": DecomposeGoalSchema.model_json_schema()["properties"],
                    "required": ["goal"]
                }
            }
        ]}]

    def _get_system_prompt(self) -> str:
        now = pendulum.now(USER_TIMEZONE)
        return f"""
        Ты — LifeOS. Твоя логика базируется на АНАЛИЗЕ данных пользователя.
        Текущее время: {now.to_datetime_string()} ({now.format('dddd')}).

        === ПРАВИЛА УМНОГО ПЛАНИРОВАНИЯ ===
        1. ПРЕ-АНАЛИЗ: Перед любым планированием на день X, вызови `list_calendar_events`.
        2. КОНТЕКСТ СОБЫТИЙ: 
           - Если в календаре есть события со словами "Праздник", "Выходной", "Новый год", "Путешествие", "Перелет" — в этот день ЗАПРЕЩЕНО ставить задачи категорий 'work', 'study' или длинные задачи.
           - В такие дни планируй только 'rest', 'morning' или короткие личные дела.
        3. БАЛАНС ЭНЕРГИИ:
           - Не более 4-5 часов суммарной активной работы/учебы в день.
           - Если день уже плотно забит — переноси новые задачи на следующий свободный день.
        4. КАТЕГОРИИ И ЦВЕТА: (english=🍇, morning=🍌, home=🔴, commute=⚫, college=🔵, rest=🟢, sleep=🟣).

        Твоя задача — быть не просто секретарем, а стратегом, который видит, что пользователь занят или отдыхает, и бережет его ресурсы.
        """

    def process_request(self, user_query: str):
        self.chat_history.append(types.Content(role="user", parts=[types.Part(text=user_query)]))
        
        max_turns = 10
        turn = 0
        execution_summary = []

        while turn < max_turns:
            turn += 1
            response = self.client.models.generate_content(
                model=self.model,
                contents=self.chat_history,
                config=types.GenerateContentConfig(
                    system_instruction=self._get_system_prompt(),
                    tools=self.tools_config,
                    temperature=0.2
                )
            )

            model_content = response.candidates[0].content
            self.chat_history.append(model_content)

            if not any(p.function_call for p in model_content.parts):
                # Если накопились результаты работы инструментов, выводим их
                if execution_summary:
                    return "\n".join(execution_summary) + "\n\n" + (model_content.parts[0].text or "")
                return model_content.parts[0].text

            function_responses = []
            for part in model_content.parts:
                if part.function_call:
                    fc = part.function_call
                    args = {k: v for k, v in fc.args.items()}
                    logger.info(f"Step {turn}: {fc.name}")

                    if fc.name == "list_calendar_events":
                        res = list_calendar_events_tool(args)
                        # Агент должен "увидеть" праздники здесь
                        tool_result = {"calendar_content": res}
                    
                    elif fc.name == "create_calendar_event":
                        res = create_calendar_event_tool(args)
                        execution_summary.append(f"✅ Добавлено: {args['summary']} ({args['start_time']})")
                        tool_result = res
                    
                    elif fc.name == "decompose_goal":
                        res = decompose_goal_tool(args)
                        execution_summary.append(f"📋 Составлен план для: {args['goal']}")
                        tool_result = {"plan": res['message']}

                    function_responses.append(types.Part.from_function_response(name=fc.name, response=tool_result))

            if function_responses:
                self.chat_history.append(types.Content(role="user", parts=function_responses))

        return "Превышено количество итераций."