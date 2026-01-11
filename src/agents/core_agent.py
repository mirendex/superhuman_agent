import os
import json
import re
import html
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
    resolve_overlaps_tool, 
    GoogleCalendarManager,
    find_calendar_slots_tool,
    get_calendar_density_tool,
    # Tasks API
    list_tasks_tool,
    create_task_tool,
    update_task_tool,
    delete_task_tool,
    complete_task_tool,
    list_task_lists_tool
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
from src.tools.health_tools import get_health_data_tool
from src.database.memory import AgentMemory

# ==========================================
# ОПРЕДЕЛЕНИЕ ИНСТРУМЕНТОВ (TOOLS SCHEMAS)
# ==========================================

IDLE_TOOLS = [
    {
        "type": "function", 
        "function": {
            "name": "list_calendar_events", 
            "description": "Посмотреть список событий. Используй это ПЕРВЫМ ШАГОМ, чтобы понять контекст дня.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "date": {"type": "string"}, 
                    "days": {"type": "integer"}
                }, 
                "required": ["date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "find_calendar_slots",
            "description": "Найти свободное время. ИСПОЛЬЗУЙ ЭТО, если create_event вернул ошибку 'Конфликт' или если ты видишь, что день сильно загружен.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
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
            "description": "Создать событие. Инструмент САМ проверит пересечения. Если вернется ошибка — не пробуй то же самое время, используй find_calendar_slots.", 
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
                    },
                    "auto_resolve": {
                        "type": "boolean",
                        "description": "Если true (по умолчанию), при конфликте сдвинет время на ближайшее свободное (+3 часа)."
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
            "description": "Изменить событие.",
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
            "description": "ЭКСТРЕННЫЙ ПЕРЕНОС: Передвинуть ВСЕ события дня на другую дату. Используй, если пользователь говорит 'Заболел, перенеси всё на завтра'.",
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
            "description": "ОПТИМИЗАЦИЯ ГРАФИКА: Изменить МНОГО событий за один раз.",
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
            "name": "resolve_overlaps",
            "description": "ПОЧИНИТЬ РАСПИСАНИЕ. Автоматически устраняет накладки.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "buffer_minutes": {"type": "integer", "description": "Желаемый отступ (по умолчанию 10)"}
                },
                "required": ["date"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "save_user_fact", 
            "description": "Запомнить важный контекст (предпочтения, факты).", 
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
            "description": "Посмотреть список всех сохраненных фактов и их ID.",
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
            "description": "Удалить или изменить факт о пользователе.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["delete", "edit"]},
                    "fact_id": {"type": "integer"},
                    "new_text": {"type": "string", "description": "Только для action='edit'"}
                },
                "required": ["action", "fact_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "forget_topic",
            "description": "ПОЛНОЕ УДАЛЕНИЕ знаний о теме (если пользователь передумал заниматься чем-то).",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"}
                },
                "required": ["topic"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_health_data",
            "description": "Получить данные о здоровье: шаги, сон, пульс, вес.",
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
            "description": "Задать вопрос врачу (Health Coach) или записать еду.", 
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
                    "new_roadmap_json": {"type": "string"}
                },
                "required": ["new_roadmap_json"]
            }
        }
    },
    # ==========================================
    # GOOGLE TASKS (ЗАДАЧИ)
    # ==========================================
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "Показать список задач (Google Tasks). Используй для просмотра TODO-листа.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_list_name": {"type": "string", "description": "Имя списка (опционально, по умолчанию основной)"},
                    "show_completed": {"type": "boolean", "description": "Показывать выполненные (по умолчанию false)"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Создать новую задачу. Используй для TODO/напоминаний без конкретного времени.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Название задачи"},
                    "notes": {"type": "string", "description": "Описание/заметки (опционально)"},
                    "due_date": {"type": "string", "description": "Дедлайн YYYY-MM-DD (опционально)"},
                    "task_list_name": {"type": "string", "description": "Имя списка (опционально)"}
                },
                "required": ["title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Отметить задачу выполненной.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "ID задачи (получи из list_tasks)"},
                    "task_list_name": {"type": "string", "description": "Имя списка (опционально)"}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Изменить задачу (название, дедлайн, заметки).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "ID задачи"},
                    "title": {"type": "string", "description": "Новое название (опционально)"},
                    "notes": {"type": "string", "description": "Новое описание (опционально)"},
                    "due_date": {"type": "string", "description": "Новый дедлайн YYYY-MM-DD (опционально)"},
                    "completed": {"type": "boolean", "description": "Отметить выполненной (опционально)"},
                    "task_list_name": {"type": "string", "description": "Имя списка (опционально)"}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_task",
            "description": "Удалить задачу.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "ID задачи"},
                    "task_list_name": {"type": "string", "description": "Имя списка (опционально)"}
                },
                "required": ["task_id"]
            }
        }
    }
]

# ==========================================
# ОСНОВНОЙ АГЕНТ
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
        return await self.client.chat.completions.create(**kwargs)

    @trace_span("classify_intent")
    async def _classify_intent(self, user_text: str) -> str:
        try:
            resp = await self._safe_api_call(
                model=self.model,
                messages=[{
                    "role": "system", 
                    "content": """
                    Classify intent JSON: {"intent": "COMMAND" | "STRATEGY_UPDATE" | "NEW_GOAL" | "CHAT"}
                    
                    COMMAND: Работа с календарем, бытовые задачи, факты, мелкие предпочтения.
                    STRATEGY_UPDATE: Глобальные изменения жизненного вектора (профессия, удаление целей).
                    NEW_GOAL: Новые долгосрочные проекты с нуля (выучить язык, похудеть).
                    CHAT: Разговор без призыва к действию.
                    """
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except: return "CHAT"

    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        profile = self.memory.get_profile_str()
        goals = self.memory.get_active_goals_context()
        
        if 0 <= now.hour < 5: part_of_day = "ГЛУБОКАЯ НОЧЬ"
        elif 5 <= now.hour < 12: part_of_day = "УТРО"
        elif 12 <= now.hour < 18: part_of_day = "ДЕНЬ"
        elif 18 <= now.hour < 23: part_of_day = "ВЕЧЕР"
        else: part_of_day = "НОЧЬ"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            # Получаем обзор ближайших 2 дней для контекста
            today_ev = self.calendar_manager.list_events(now.to_date_string(), days=2)
        except: today_ev = "Нет данных."
        
        return (
            f"📅 СЕЙЧАС: {time_str} (День недели: {now.day_of_week})\n"
            f"TZ: {self.user_tz}\n"
            f"{profile}\n"
            f"{goals}\n"
            f"📆 КАЛЕНДАРЬ (Ближайшие 48ч):\n{today_ev}"
        )

    @trace_span("agent_run")
    async def run(self, user_text: str):
        """Основная точка входа для обработки сообщения пользователя."""
        
        # 1. Проверка безопасности
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. ПЕРЕХВАТ СИСТЕМНЫХ КОМАНД СБРОСА
        if user_text.strip() == "/reset_planning":
            self.memory.set_planning_phase("IDLE")
            deleted_count = self.memory._clean_planning_artifacts()
            return f"❌ Создание стратегии отменено. Все временные данные удалены ({deleted_count}). Календарь не затронут."
            
        if user_text.strip() == "/reset":
            self.memory.clear_history()
            self.memory.set_planning_phase("IDLE")
            return "🧹 Чат очищен."
            
        # 3. Обработка системных событий
        if user_text.startswith("SYSTEM_EVENT:"):
            return await self._handle_chat_mode(user_text)
        
        # 4. Классификация намерения и определение фазы
        intent = await self._classify_intent(user_text)
        current_phase = self.memory.get_planning_phase()

        # --- ЛОГИКА МАРШРУТИЗАЦИИ ---
        
        # Если мы в процессе планирования, ЛЮБОЕ сообщение (кроме явной отмены) отправляем Стратегу.
        if current_phase != "IDLE":
             return self._sanitize_html(await self.strategist.run_conversation(user_text))

        # Запуск новой цели -> переход к Стратегу
        if intent == "NEW_GOAL":
            self.memory.set_planning_phase("PHASE_0_INTERVIEW")
            self.memory.save_fact(f"TEMP_GOAL_CONTEXT: {user_text}", "planning_temp")
            return self._sanitize_html(await self.strategist.run_conversation(user_text))
            
        # Обычный чат / Команды
        extra_instruction = ""
        if intent == "STRATEGY_UPDATE":
            extra_instruction = "\n\nSYSTEM ENFORCEMENT: Пользователь меняет долгосрочные планы. Вызови update_strategy и почисти память от черновиков."
        
        return self.security.sanitize_output(
            await self._handle_chat_mode(user_text + extra_instruction)
        )

    async def _handle_chat_mode(self, user_text: str) -> str:
        """Режим 'Умного помощника' с доступом к инструментам."""
        context_str = await self._construct_context()
        
        # 🔥 ОБНОВЛЕННЫЙ СИСТЕМНЫЙ ПРОМПТ С ВИЗУАЛЬНОЙ СИСТЕМОЙ 🔥
        system_prompt = f"""
        Ты — LifeOS Partner.
        
        КОНТЕКСТ:
        {context_str}
        
        🕒 **РАБОТА СО ВРЕМЕНЕМ:**
        В данных календаря события помечены статусами:
        - ✅ [ЗАВЕРШЕНО] — Это уже в прошлом. НЕ ПРЕДЛАГАЙ пользователю это делать. Говори об этом только в прошедшем времени ("Ты уже сходил на английский").
        - 🔥 [ИДЕТ СЕЙЧАС] — Это активная задача прямо сейчас. Говори в настоящем времени ("Ты сейчас на тренировке").
        - 🕒 (без меток) — Это будущие события. Можно планировать и корректировать.
        
        🎨 **ВИЗУАЛЬНЫЙ СТИЛЬ И ЭМОДЗИ (DESIGN SYSTEM):**
        Используй эмодзи как визуальные маркеры для улучшения читаемости (Scannability):
        
        1. **Статусы:**
           - ✅ Успех / Сделано / Записано
           - ⚠️ Важное предупреждение / Конфликт / Ошибка
           - ❌ Отмена / Критическая ошибка
           - ⏳ Ожидание / Процесс
           
        2. **Календарь и Время:**
           - 📅 Дата / День
           - 🕒 Время / Слот
           - 📌 Событие
           - 👔 Работа / Карьера
           - 🎓 Учеба
           - 🏠 Быт / Chores
           
        3. **Здоровье:**
           - 🍏 Еда / Питание
           - 🏃 Спорт / Активность
           - 💤 Сон
           - 💊 Восстановление / Лекарства
           - 🩺 Доктор / Медицина
           
        4. **Мышление:**
           - 🧠 Анализ / Память
           - 💡 Идея / Инсайт
           - 🤖 Системное сообщение
        
        ⚠️ АЛГОРИТМ РАБОТЫ (СТРОГОЕ СОБЛЮДЕНИЕ):
        
        1. **ПЛАНИРОВАНИЕ И КОНТЕКСТ:**
           - Сначала вызови `list_calendar_events`, чтобы понять загрузку и контекст (чтобы ставить задачи рядом логически, например, бытовые дела вместе).
           - 🛑 ВНИМАНИЕ: Если видишь в списке пометку "🛑 ДЛИТЕЛЬНОЕ СОБЫТИЕ" или "ВЕСЬ ДЕНЬ" — этот день ПОЛНОСТЬЮ ЗАНЯТ. Ищи другой день.
           - ⏰ СВЕРЯЙ ЧАСЫ: Смотри на текущее время в контексте. Если сейчас 16:30, а задача была в 13:00 — она ПРОШЛА (✅).
           
        2. **ПРОВЕРКА ВРЕМЕНИ И СОЗДАНИЕ:**
           - Даже если тебе кажется, что место есть, при создании события (`Calendar`) инструмент сам проверит конфликты.
           - Если инструмент вернет ошибку "Пересечение с..." или "Весь день занят" -> НЕ ПЫТАЙСЯ вставить туда же.
           - Сразу используй `find_calendar_slots`, чтобы найти гарантированно свободное время.
           
        3. **🚨 ЗДОРОВЬЕ (КРИТИЧЕСКИ ВАЖНО):**
           - ТЫ НЕ ВРАЧ! НИКОГДА не давай медицинские советы самостоятельно.
           - При ЛЮБЫХ вопросах о: боли, травмах, болезнях, симптомах, лекарствах, можно ли заниматься спортом, диетах, питании, еде —
             ОБЯЗАТЕЛЬНО вызови `consult_health_specialist` ПЕРВЫМ ШАГОМ.
           - Примеры: "болит колено", "можно бегать?", "что съесть?", "температура", "голова болит" -> consult_health_specialist.
           - НЕ ОТВЕЧАЙ на такие вопросы без вызова инструмента, даже если ответ кажется очевидным!
           
        4. **ЗАДАЧИ (TASKS) vs СОБЫТИЯ (EVENTS):**
           - ЗАДАЧИ (create_task): Для TODO-листа, дел БЕЗ конкретного времени. Пример: "Купить молоко", "Позвонить маме".
           - СОБЫТИЯ (create_calendar_event): Для дел С КОНКРЕТНЫМ ВРЕМЕНЕМ. Пример: "Встреча в 15:00", "Тренировка в 19:00".
           - Если пользователь говорит "Напомни...", "Добавь в задачи...", "TODO..." -> используй create_task.
           - Если говорит "Запланируй...", "Поставь на...время", "Встреча в..." -> используй create_calendar_event.
           
        5. **ПРОБЛЕМЫ ГРАФИКА:**
           - Видишь накладки? -> `resolve_overlaps`.
        
        6. **ОПТИМИЗАЦИЯ:** Для массовых изменений используй `batch_update_schedule`.
        
        7. **ЕСТЕСТВЕННОСТЬ:** Не пиши названия функций юзеру. Пиши "✅ Я записал", "🧠 Я уточнил у врача", "📝 Добавил в задачи".
        
        ФОРМАТИРОВАНИЕ: Используй HTML (<b>, <i>) для красоты + эмодзи из дизайн-системы.
        """

        messages = [
            {"role": "system", "content": system_prompt},
        ] + self.memory.get_recent_history(10) + [{"role": "user", "content": user_text}]

        turn_count = 0
        max_turns = 10
        
        while turn_count < max_turns:
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=IDLE_TOOLS, tool_choice="auto"
                )
            except Exception as e: return f"⚠️ Error: {e}"

            ai_msg = response.choices[0].message
            
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Готово."
                self.memory.add_message({"role": "assistant", "content": content})
                return self._sanitize_html(content)

            messages.append(ai_msg)
            
            # Stuck Detector (Предохранитель от зацикливания)
            if turn_count == 5:
                logger.warning("Agent is stuck loop > 5. Injecting guidance.")
                messages.append({
                    "role": "system", 
                    "content": "SYSTEM WARNING: Вы тратите слишком много шагов. Прекратите гадать. Если есть конфликты календаря — вызовите 'find_calendar_slots' прямо сейчас."
                })

            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name
                if not self.security.validate_tool_usage(fn_name):
                    res = "Circuit Breaker Blocked: Too many requests."
                else:
                    args = json.loads(tool.function.arguments)
                    logger.info(f"Tool Call: {fn_name}", extra={"props": args})
                    
                    try:
                        if fn_name == "list_calendar_events": res = list_calendar_events_tool(args)
                        elif fn_name == "create_calendar_event": res = str(create_calendar_event_tool(args))
                        elif fn_name == "update_calendar_event": res = update_calendar_event_tool(args)
                        elif fn_name == "delete_calendar_event": res = delete_calendar_event_tool(args)
                        elif fn_name == "batch_update_schedule": res = batch_update_schedule_tool(args)
                        elif fn_name == "shift_day_schedule": res = shift_day_schedule_tool(args)
                        elif fn_name == "resolve_overlaps": res = resolve_overlaps_tool(args)
                        elif fn_name == "find_calendar_slots": res = find_calendar_slots_tool(args)
                        elif fn_name == "save_user_fact": res = save_user_fact_tool(args)
                        elif fn_name == "get_knowledge_base": res = get_knowledge_base_tool(args)
                        elif fn_name == "manage_memory": res = manage_memory_tool(args)
                        elif fn_name == "forget_topic": res = forget_topic_tool(args)
                        elif fn_name == "get_health_data": res = str(get_health_data_tool(args))
                        elif fn_name == "consult_health_specialist": 
                            res = await self.health_coach.run_consultation(args.get("query"), "")
                        elif fn_name == "get_current_strategy_json": res = get_current_strategy_json_tool(args)
                        elif fn_name == "update_strategy": res = update_strategy_tool(args)
                        # Google Tasks
                        elif fn_name == "list_tasks": res = list_tasks_tool(args)
                        elif fn_name == "create_task": res = create_task_tool(args)
                        elif fn_name == "update_task": res = update_task_tool(args)
                        elif fn_name == "delete_task": res = delete_task_tool(args)
                        elif fn_name == "complete_task": res = complete_task_tool(args)
                        else: res = f"Unknown Tool: {fn_name}"
                    except Exception as e: 
                        logger.error(f"Tool Execution Error ({fn_name}): {e}")
                        res = f"Error executing {fn_name}: {e}"
                
                messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
            
            turn_count += 1
            
        return "⚠️ Слишком много шагов."

    def _sanitize_html(self, text: str) -> str:
        """Конвертирует Markdown в HTML и валидирует теги для Telegram."""
        if not text: return ""
        
        # Дополнительная очистка на случай галлюцинаций
        text = re.sub(r'resolve_overlaps', '', text, flags=re.IGNORECASE)
        text = re.sub(r'shift_day_schedule', '', text, flags=re.IGNORECASE)
        text = re.sub(r'[\[\(]ID:.*?[\]\)]', '', text, flags=re.IGNORECASE)
        text = re.sub(r'^\s*[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)
        text = re.sub(r'^\s*#{1,6}\s+(.*?)\s*$', r'\n<b>\1</b>', text, flags=re.MULTILINE)
        text = re.sub(r'^\s*[\-\*]\s+', '• ', text, flags=re.MULTILINE)
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'(?<!\*)\*(.*?)\*(?!\*)', r'<i>\1</i>', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        
        # Валидация и исправление незакрытых HTML-тегов для Telegram
        text = self._fix_html_tags(text)
        
        return text.strip()
    
    def _fix_html_tags(self, text: str) -> str:
        """Закрывает незакрытые теги и удаляет невалидные для Telegram."""
        # Telegram поддерживает: b, i, u, s, code, pre, a, tg-spoiler
        allowed_tags = {'b', 'i', 'u', 's', 'code', 'pre', 'a', 'tg-spoiler'}
        
        # Стек открытых тегов
        tag_stack = []
        result = []
        i = 0
        
        while i < len(text):
            if text[i] == '<':
                # Ищем закрывающую скобку
                end = text.find('>', i)
                if end == -1:
                    # Незакрытый < — экранируем
                    result.append('&lt;')
                    i += 1
                    continue
                
                tag_content = text[i+1:end]
                
                # Проверяем на закрывающий тег
                if tag_content.startswith('/'):
                    tag_name = tag_content[1:].split()[0].lower()
                    if tag_name in allowed_tags:
                        # Проверяем, есть ли соответствующий открытый тег
                        if tag_stack and tag_stack[-1] == tag_name:
                            tag_stack.pop()
                            result.append(f'</{tag_name}>')
                        # Иначе игнорируем лишний закрывающий тег
                    i = end + 1
                    continue
                
                # Открывающий тег
                tag_name = tag_content.split()[0].lower()
                if tag_name in allowed_tags:
                    tag_stack.append(tag_name)
                    result.append(text[i:end+1])
                else:
                    # Неподдерживаемый тег — экранируем
                    result.append(html.escape(text[i:end+1]))
                
                i = end + 1
            else:
                result.append(text[i])
                i += 1
        
        # Закрываем все незакрытые теги в обратном порядке
        while tag_stack:
            tag = tag_stack.pop()
            result.append(f'</{tag}>')
        
        return ''.join(result)
    
    @staticmethod
    def strip_html(text: str) -> str:
        """Удаляет все HTML-теги для fallback plain text отправки."""
        if not text: return ""
        return re.sub(r'<[^>]+>', '', text)