import os
import json
import re
import pendulum
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.infrastructure.telemetry import logger, trace_span
from src.infrastructure.security import SecurityGuardrails
from src.agents.health_coach import HealthCoachAgent
from src.agents.strategist import StrategistAgent
from src.tools.calendar_tools import (
    list_calendar_events_tool, 
    create_calendar_event_tool,
    update_calendar_event_tool,
    delete_calendar_event_tool,
    batch_update_schedule_tool,
    shift_day_schedule_tool,
    GoogleCalendarManager
)
from src.tools.planning_tools import (
    get_current_strategy_json_tool,
    update_strategy_tool
)
from src.tools.profile_tools import (
    save_user_fact_tool,
    get_knowledge_base_tool,
    manage_memory_tool,
    forget_topic_tool
)
# Добавляем прямой импорт инструмента здоровья для Core агента
from src.tools.health_tools import get_health_data_tool

from src.database.memory import AgentMemory

# ==========================================
# ИНСТРУМЕНТЫ (TOOLS SCHEMA)
# ==========================================
IDLE_TOOLS = [
    {
        "type": "function", 
        "function": {
            "name": "list_calendar_events", 
            "description": "Посмотреть список событий. Используй, чтобы найти СВОБОДНОЕ ОКНО перед созданием задачи или прочитать ID.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD. Default: today."}, 
                    "days": {"type": "integer", "default": 3}
                }, 
                "required": ["date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "create_calendar_event", 
            "description": "Создать событие в календаре.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "summary": {"type": "string", "description": "Название события."}, 
                    "start_time": {"type": "string", "description": "ISO (YYYY-MM-DDTHH:MM:SS)."}, 
                    "duration_minutes": {"type": "integer", "description": "Длительность (обычно 60)."},
                    "color_category": {
                        "type": "string", 
                        "description": (
                            "ВЫБИРАЙ КАТЕГОРИЮ ОСМЫСЛЕННО:\n"
                            "- 'work': Работа, бизнес, IT, программирование, изучение технологий (AI, Python) для карьеры.\n"
                            "- 'english': Английский язык.\n"
                            "- 'college': ТОЛЬКО Университет/Колледж (пары, экзамены, зачеты).\n"
                            "- 'rest': Отдых, развлечения, встречи с друзьями, кино.\n"
                            "- 'chores': Бытовые дела, магазины, врачи, семья.\n"
                            "- 'banana': Еда, утренняя рутина.\n"
                            "- 'sleep': Сон.\n"
                            "- 'transport': Дорога."
                        ),
                        "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport"]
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
            "description": "Изменить ОДНО событие (время, название или категорию). Для массовых изменений используй batch_update_schedule.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "string", "description": "ID события (возьми из list_calendar_events)"},
                    "summary": {"type": "string", "description": "Новое название (опционально)"},
                    "start_time": {"type": "string", "description": "Новое время ISO (опционально)"},
                    "duration_minutes": {"type": "integer", "description": "Новая длительность (опционально)"},
                    "color_category": {"type": "string", "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport"]}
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
            "name": "shift_day_schedule",
            "description": "ЭКСТРЕННЫЙ ПЕРЕНОС: Передвинуть ВСЕ события дня на другую дату. Используй, если пользователь говорит 'Заболел, перенеси всё на завтра' или 'Сдвинь график'. Это происходит мгновенно.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_date": {"type": "string", "description": "Откуда берем (YYYY-MM-DD)"},
                    "target_date": {"type": "string", "description": "Куда ставим (YYYY-MM-DD)"}
                },
                "required": ["source_date", "target_date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "batch_update_schedule",
            "description": "ОПТИМИЗАЦИЯ ГРАФИКА: Используй этот инструмент, чтобы изменить МНОГО событий за один раз. Сначала прочитай календарь (list_events), придумай новый план, а затем пришли полный список изменений в этот инструмент.",
            "parameters": {
                "type": "object",
                "properties": {
                    "moves": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "event_id": {"type": "string"},
                                "new_start_time": {"type": "string", "description": "ISO format"},
                                "new_end_time": {"type": "string", "description": "ISO format"}
                            }
                        }
                    }
                },
                "required": ["moves"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "save_user_fact", 
            "description": "Запомнить важный контекст (например: 'пользователь любит бегать по утрам' или 'не любит встречи до 11:00').", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "fact_text": {"type": "string"}, 
                    "category": {"type": "string", "enum": ["health", "preferences", "work", "goals", "general"]}
                }, 
                "required": ["fact_text", "category"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_knowledge_base",
            "description": "Посмотреть список всех сохраненных фактов и их ID. Используй перед удалением или изменением памяти.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "manage_memory",
            "description": "Удалить или изменить факт о пользователе. СНАЧАЛА вызови get_knowledge_base, чтобы узнать ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["delete", "edit"]},
                    "fact_id": {"type": "integer", "description": "ID факта из базы"},
                    "new_text": {"type": "string", "description": "Новый текст (только для action='edit')"}
                },
                "required": ["action", "fact_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "forget_topic",
            "description": "ПОЛНОЕ УДАЛЕНИЕ знаний о теме. Испольуй, когда пользователь говорит 'Я передумал насчет X' или 'Убери X из планов'. Это удалит все старые факты об X.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Предмет, который нужно забыть (например: 'игра на гитаре', 'уроки французского')."}
                },
                "required": ["topic"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_health_data",
            "description": "Получить данные о здоровье напрямую: шаги (steps), сон (sleep), восстановление/пульс (recovery), вес (weight), калории (calories).",
            "parameters": {
                "type": "object", 
                "properties": {
                    "metric_type": {"type": "string", "enum": ["steps", "sleep", "recovery", "weight", "calories"]}, 
                    "date": {"type": "string", "description": "YYYY-MM-DD or 'today'"}
                }, 
                "required": ["metric_type", "date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "consult_health_specialist", 
            "description": "Задать сложный вопрос врачу (Health Coach) или записать еду.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "query": {"type": "string"}
                }, 
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_strategy_json",
            "description": "Прочитать структуру текущей долгосрочной цели.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_strategy",
            "description": "Изменить долгосрочный план.",
            "parameters": {
                "type": "object",
                "properties": {
                    "new_roadmap_json": {
                        "type": "string", 
                        "description": "Исправленный JSON стратегии (со всеми фазами и задачами)"
                    }
                },
                "required": ["new_roadmap_json"]
            }
        }
    }
]

# ==========================================
# CORE AGENT CLASS
# ==========================================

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
        self.security = SecurityGuardrails()

    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)), 
        stop=stop_after_attempt(3), 
        wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    @trace_span("llm_call")
    async def _safe_api_call(self, **kwargs):
        """Безопасный вызов LLM с повторными попытками."""
        return await self.client.chat.completions.create(**kwargs)

    @trace_span("classify_intent")
    async def _classify_intent(self, user_text: str) -> str:
        """Определяет намерение пользователя."""
        try:
            resp = await self._safe_api_call(
                model=self.model,
                messages=[{
                    "role": "system", 
                    "content": """
                    Classify intent JSON: {"intent": "COMMAND" | "STRATEGY_UPDATE" | "NEW_GOAL" | "CHAT"}
                    
                    COMMAND: 
                    - Работа с календарем ("Поставь встречу").
                    - Вопросы про факты ("Сколько шагов?").
                    - Сохранение мелких фактов ("Я теперь веган", "Хочу набрать массу", "Не люблю рыбу").
                    
                    STRATEGY_UPDATE:
                    - ТОЛЬКО ГЛОБАЛЬНЫЕ изменения жизненного вектора ("Хочу сменить профессию", "Удалить цель про гитару").
                    - НЕ ИСПОЛЬЗУЙ этот интент для настроек веса/диеты/спорта (это COMMAND -> save_user_fact).
                    
                    NEW_GOAL: 
                    - Создание НОВЫХ глобальных проектов С НУЛЯ.
                    
                    CHAT: Разговор.
                    """
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except: return "CHAT"

    async def _construct_context(self) -> str:
        """Собирает динамический контекст: время, профиль, календарь."""
        now = pendulum.now(self.user_tz)
        profile = self.memory.get_profile_str()
        goals = self.memory.get_active_goals_context()
        
        # Эмпатия к циркадным ритмам
        if 0 <= now.hour < 5: 
            part_of_day = "ГЛУБОКАЯ НОЧЬ (Пользователь должен спать! Будь краток и отправляй в кровать)"
        elif 5 <= now.hour < 12: 
            part_of_day = "УТРО (Время энергии и планов)"
        elif 12 <= now.hour < 18: 
            part_of_day = "ДЕНЬ (Время рабочего фокуса)"
        elif 18 <= now.hour < 23: 
            part_of_day = "ВЕЧЕР (Подведение итогов, замедление)"
        else: 
            part_of_day = "НОЧЬ"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            # Читаем календарь на 2 дня вперед для контекста
            today_ev = self.calendar_manager.list_events(now.to_date_string(), days=2)
        except: today_ev = "Нет данных."
        
        return (
            f"📅 СЕЙЧАС: {time_str} (День недели: {now.day_of_week})\n"
            f"TZ: {self.user_tz}\n"
            f"{profile}\n"
            f"{goals}\n"
            f"📆 КАЛЕНДАРЬ НА СЕГОДНЯ/ЗАВТРА:\n{today_ev}"
        )

    @trace_span("agent_run")
    async def run(self, user_text: str):
        """Основная точка входа для обработки сообщения пользователя."""
        
        # 1. Проверка безопасности (Prompt Injection)
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. Команды управления сессией
        if user_text.strip() == "/reset":
            self.memory.clear_history()
            self.memory.set_planning_phase("IDLE")
            return "🧹 Память сессии очищена."
        
        # 3. Обработка системных событий (например, Вечерний брифинг)
        if user_text.startswith("SYSTEM_EVENT:"):
            return await self._handle_chat_mode(user_text)

        # 4. Классификация намерения
        intent = await self._classify_intent(user_text)
        current_phase = self.memory.get_planning_phase()

        # Если идет планирование стратегии, но пользователь дает срочную команду -> прерываем
        if intent == "COMMAND" and current_phase != "IDLE":
             logger.warning(f"Force exiting planning phase '{current_phase}' due to explicit COMMAND.")
             self.memory.set_planning_phase("IDLE")
             current_phase = "IDLE"

        # 5. Маршрутизация
        extra_instruction = ""
        if intent == "STRATEGY_UPDATE":
            extra_instruction = "\n\nSYSTEM ENFORCEMENT: Пользователь меняет долгосрочные планы. Вызови update_strategy и почисти память от черновиков."
        
        if intent in ["COMMAND", "STRATEGY_UPDATE"]:
            return self.security.sanitize_output(
                await self._handle_chat_mode(user_text + extra_instruction)
            )

        # Если мы внутри диалога планирования (StrategistAgent)
        if current_phase != "IDLE":
            return self._sanitize_html(await self.strategist.run_conversation(user_text))

        # Запуск создания новой цели (Интервью)
        if intent == "NEW_GOAL":
            self.memory.set_planning_phase("PHASE_0_INTERVIEW")
            return self._sanitize_html(await self.strategist.run_conversation(user_text))
            
        # Обычный чат
        return self.security.sanitize_output(await self._handle_chat_mode(user_text))

    async def _handle_chat_mode(self, user_text: str) -> str:
        """Режим 'Умного помощника' с доступом к инструментам."""
        context_str = await self._construct_context()
        
        system_prompt = f"""
        Ты — LifeOS Partner, умный и проактивный ассистент.
        Твоя задача — не просто выполнять команды, а ОПТИМИЗИРОВАТЬ жизнь пользователя.
        
        КОНТЕКСТ:
        {context_str}
        
        ПРИНЦИПЫ:
        1. **Оптимизация:** Если нужно изменить много задач, используй `batch_update_schedule` или `shift_day_schedule`. Не меняй задачи по одной.
        2. **Календарь:** Сначала читай (`list_calendar_events`), потом действуй. Не ставь встречи внахлест.
        3. **Здоровье и Энергия:** - Если в профиле есть активные теги (#health_issue, #injury) или контекст говорит о низкой энергии -> СНИЖАЙ нагрузку.
           - Если пользователь спрашивает о шагах/сне/весе -> используй `get_health_data` немедленно.
           - Если время позднее -> предлагай перенести дела на завтра.
        4. **Стратегия:** Для отмены целей используй `update_strategy` + `forget_topic`.
        5. **Чистота:** Не показывай ID пользователю. Форматируй ответ красиво (HTML теги <b>, <i>).
        """

        messages = [
            {"role": "system", "content": system_prompt},
        ] + self.memory.get_recent_history(10) + [{"role": "user", "content": user_text}]

        turn_count = 0
        max_turns = 6
        
        while turn_count < max_turns:
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=IDLE_TOOLS, tool_choice="auto"
                )
            except Exception as e: return f"⚠️ Error: {e}"

            ai_msg = response.choices[0].message
            
            # Если нет вызова инструмента - отдаем ответ пользователю
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Готово."
                self.memory.add_message({"role": "assistant", "content": content})
                return self._sanitize_html(content)

            # Добавляем ответ модели в историю
            messages.append(ai_msg)
            
            # Выполняем инструменты
            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name
                
                # Circuit Breaker Check
                if not self.security.validate_tool_usage(fn_name):
                    res = "Circuit Breaker Blocked: Too many requests."
                else:
                    args = json.loads(tool.function.arguments)
                    logger.info(f"Tool Call: {fn_name}", extra={"props": args})
                    
                    try:
                        # --- Calendar Tools ---
                        if fn_name == "list_calendar_events": res = list_calendar_events_tool(args)
                        elif fn_name == "create_calendar_event": res = str(create_calendar_event_tool(args))
                        elif fn_name == "update_calendar_event": res = update_calendar_event_tool(args)
                        elif fn_name == "delete_calendar_event": res = delete_calendar_event_tool(args)
                        elif fn_name == "batch_update_schedule": res = batch_update_schedule_tool(args)
                        elif fn_name == "shift_day_schedule": res = shift_day_schedule_tool(args)
                        
                        # --- Memory Tools ---
                        elif fn_name == "save_user_fact": res = save_user_fact_tool(args)
                        elif fn_name == "get_knowledge_base": res = get_knowledge_base_tool(args)
                        elif fn_name == "manage_memory": res = manage_memory_tool(args)
                        elif fn_name == "forget_topic": res = forget_topic_tool(args)
                        
                        # --- Health & Strategy ---
                        elif fn_name == "get_health_data": 
                            # Прямой вызов инструмента без HealthCoach
                            res = str(get_health_data_tool(args))
                        
                        elif fn_name == "consult_health_specialist": 
                            # Передаем контекст здоровья, если он был в сообщении
                            res = await self.health_coach.run_consultation(args.get("query"), "")
                            
                        elif fn_name == "get_current_strategy_json": res = get_current_strategy_json_tool(args)
                        elif fn_name == "update_strategy": res = update_strategy_tool(args)
                        
                        else: res = f"Unknown Tool: {fn_name}"
                        
                    except Exception as e: 
                        logger.error(f"Tool Execution Error ({fn_name}): {e}")
                        res = f"Error executing {fn_name}: {e}"
                
                messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
            
            turn_count += 1
            
        return "⚠️ Слишком много шагов, я остановился, чтобы не зациклиться. Попробуй уточнить задачу."

    def _sanitize_html(self, text: str) -> str:
        """Очистка и форматирование ответа для Telegram."""
        if not text: return ""
        # Удаляем технические ID из текста
        text = re.sub(r'[\[\(]ID:.*?[\]\)]', '', text, flags=re.IGNORECASE)
        # Убираем лишние разделители
        text = re.sub(r'^\s*[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)
        # Превращаем Markdown заголовки в жирный текст
        text = re.sub(r'^\s*#{1,6}\s+(.*?)\s*$', r'\n<b>\1</b>', text, flags=re.MULTILINE)
        # Markdown списки в буллеты
        text = re.sub(r'^\s*[\-\*]\s+', '• ', text, flags=re.MULTILINE)
        # Жирный текст
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        # Курсив (если не внутри жирного)
        text = re.sub(r'(?<!\*)\*(.*?)\*(?!\*)', r'<i>\1</i>', text)
        # Убираем множественные переносы строк
        text = re.sub(r'\n{3,}', '\n\n', text)
        return text.strip()