import os
import json
import re
import html
import pendulum
from typing import Optional, Callable, Awaitable
from bs4 import BeautifulSoup, NavigableString
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.infrastructure.telemetry import logger, trace_span
from src.infrastructure.security import SecurityGuardrails
from src.infrastructure.container import get_container
from src.agents.health_coach import HealthCoachAgent
from src.agents.strategist import StrategistAgent
from src.prompts import get_prompt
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
from src.tools.health_tools import get_health_data_tool, log_nutrition_tool
from src.tools.notification_tools import (
    schedule_notification_tool,
    list_scheduled_notifications_tool,
    cancel_notification_tool
)

# AgentMemory импортируется лениво в property методах

# ==========================================
# ОПРЕДЕЛЕНИЕ ИНСТРУМЕНТОВ (TOOLS SCHEMAS)
# ==========================================
# Инструменты разбиты на категории для динамической подгрузки.
# Это экономит токены: вместо отправки всех 20+ инструментов,
# отправляем только релевантные для текущего intent.

# --- БАЗОВЫЕ ИНСТРУМЕНТЫ (всегда доступны) ---
BASE_TOOLS = [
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
]

# --- ИНСТРУМЕНТЫ КАЛЕНДАРЯ ---
CALENDAR_TOOLS = [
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
]

# --- ИНСТРУМЕНТЫ ЗДОРОВЬЯ ---
HEALTH_TOOLS = [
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
            "name": "log_nutrition", 
            "description": "Записать еду (КБЖУ) в Google Fit. Используй это для записи питания.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "food_item_name": {"type": "string", "description": "Название блюда"},
                    "calories": {"type": "integer", "description": "Калории"},
                    "protein": {"type": "integer", "description": "Белки (г)"},
                    "fat": {"type": "integer", "description": "Жиры (г)"},
                    "carbs": {"type": "integer", "description": "Углеводы (г)"},
                    "meal_type": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]}
                }, 
                "required": ["food_item_name", "calories"]
            }
        }
    },
    {
        "type": "function", 
        "function": {
            "name": "consult_health_specialist", 
            "description": "Задать вопрос врачу (Health Coach). ИСПОЛЬЗУЙ ТОЛЬКО для медицинских вопросов, НЕ для записи еды.", 
            "parameters": {
                "type": "object", 
                "properties": {
                    "query": {"type": "string"}
                }, 
                "required": ["query"]
            }
        }
    },
]

# --- ИНСТРУМЕНТЫ ЗАДАЧ (Google Tasks) ---
TASKS_TOOLS = [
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
    },
]

# --- ИНСТРУМЕНТЫ НАПОМИНАНИЙ ---
NOTIFICATIONS_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "schedule_notification",
            "description": "Запланировать напоминание пользователю. Используй для проактивных напоминаний (выпить воды, сделать перерыв, и т.д.).",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Текст напоминания"},
                    "time": {
                        "type": "string", 
                        "description": "Время: ISO (2026-01-11T14:30:00) или относительное (+2h, +30m, +1d, +1h30m)"
                    }
                },
                "required": ["message", "time"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_notifications",
            "description": "Посмотреть список запланированных напоминаний.",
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
            "name": "cancel_notification",
            "description": "Отменить запланированное напоминание.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "ID напоминания (получи из list_notifications)"}
                },
                "required": ["job_id"]
            }
        }
    },
]

# --- ИНСТРУМЕНТЫ СТРАТЕГИИ ---
STRATEGY_TOOLS = [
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
]

# --- ИНСТРУМЕНТЫ ПАМЯТИ (расширенные) ---
MEMORY_TOOLS = [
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
]


def get_tools_for_intent(intent: str) -> list:
    """
    Динамически собирает список инструментов на основе intent.
    
    Это экономит ~60-70% токенов на описание инструментов:
    - Вместо ~4000 токенов (все 20+ инструментов)
    - Отправляем ~1200-1500 токенов (BASE + 1 категория)
    
    Args:
        intent: Классифицированный intent пользователя
        
    Returns:
        Список инструментов для данного intent
    """
    # Базовые инструменты всегда доступны
    tools = BASE_TOOLS.copy()
    
    # Добавляем специфические инструменты по intent
    if intent in ("CALENDAR", "COMMAND"):
        # Календарь — самый частый кейс, включаем полностью
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)  # Задачи часто связаны с календарём
        
    elif intent == "HEALTH":
        tools.extend(HEALTH_TOOLS)
        
    elif intent == "TASKS":
        tools.extend(TASKS_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # Только просмотр и поиск слотов
        
    elif intent == "NOTIFICATIONS":
        tools.extend(NOTIFICATIONS_TOOLS)
        
    elif intent == "STRATEGY_UPDATE":
        tools.extend(STRATEGY_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # Для контекста
        
    elif intent == "MEMORY":
        tools.extend(MEMORY_TOOLS)
        
    elif intent == "CHAT":
        # Для простого чата — минимальный набор
        # Но добавим возможность сохранить факт (уже в BASE)
        pass
        
    else:
        # Fallback: COMMAND или неизвестный intent — даём календарь + задачи
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)
    
    return tools


# Для обратной совместимости (если где-то используется IDLE_TOOLS напрямую)
IDLE_TOOLS = (
    BASE_TOOLS + 
    CALENDAR_TOOLS + 
    HEALTH_TOOLS + 
    TASKS_TOOLS + 
    NOTIFICATIONS_TOOLS + 
    STRATEGY_TOOLS + 
    MEMORY_TOOLS
)

# ==========================================
# ОСНОВНОЙ АГЕНТ
# ==========================================

class LifeOSAgent:
    # Токен-ориентированное управление историей
    # Агрессивные лимиты для экономии токенов
    CONTEXT_WINDOW_TOKENS = 32_000  # Консервативный лимит для избежания "тупления"
    TOKEN_COMPRESSION_THRESHOLD = 0.30  # Сжимаем рано (при 30% заполнении ~9600 токенов)
    HISTORY_KEEP_RECENT = 4  # Последние 4 сообщения (2 пары user/assistant)
    RESERVED_TOKENS_FOR_RESPONSE = 4_000  # Резерв для ответа модели
    MAX_HISTORY_MESSAGES = 10  # Жёсткий лимит (было 15)
    
    def __init__(self, container=None):
        """
        Инициализация агента.
        
        Args:
            container: ServiceContainer с зависимостями. 
                       Если None, будет использован глобальный контейнер.
        """
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.model = "google/gemini-3-flash-preview"
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        
        # Получаем зависимости из контейнера или создаём локально
        self._container = container
        
        # Для обратной совместимости: если контейнер не передан, 
        # создаём локальные экземпляры (но используем их как fallback)
        self._local_memory = None
        self._local_health_coach = None
        self._local_strategist = None
        
        self.calendar_manager = GoogleCalendarManager()
        self.security = SecurityGuardrails()
    
    @property
    def memory(self):
        """Получает memory из контейнера или создаёт локально."""
        if self._container:
            try:
                return self._container.memory
            except RuntimeError:
                pass
        # Fallback: попробовать глобальный контейнер
        try:
            return get_container().memory
        except RuntimeError:
            pass
        # Fallback: создать локальный экземпляр
        if self._local_memory is None:
            from src.database.memory import AgentMemory
            self._local_memory = AgentMemory()
        return self._local_memory
    
    @property
    def health_coach(self):
        """Получает health_coach из контейнера или создаёт локально."""
        if self._container:
            try:
                return self._container.health_coach
            except RuntimeError:
                pass
        try:
            return get_container().health_coach
        except RuntimeError:
            pass
        if self._local_health_coach is None:
            self._local_health_coach = HealthCoachAgent()
        return self._local_health_coach
    
    @property
    def strategist(self):
        """Получает strategist из контейнера или создаёт локально."""
        if self._container:
            try:
                return self._container.strategist
            except RuntimeError:
                pass
        try:
            return get_container().strategist
        except RuntimeError:
            pass
        if self._local_strategist is None:
            self._local_strategist = StrategistAgent()
        return self._local_strategist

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
                    "content": get_prompt("core_agent.intent_classifier")
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except: return "CHAT"

    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        profile = await self.memory.get_profile_str()
        goals = await self.memory.get_active_goals_context()
        
        if 0 <= now.hour < 5: part_of_day = "ГЛУБОКАЯ НОЧЬ"
        elif 5 <= now.hour < 12: part_of_day = "УТРО"
        elif 12 <= now.hour < 18: part_of_day = "ДЕНЬ"
        elif 18 <= now.hour < 23: part_of_day = "ВЕЧЕР"
        else: part_of_day = "НОЧЬ"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            # 💡 Используем компактный формат для экономии токенов
            today_ev = await self.calendar_manager.get_compact_events(
                now.to_date_string(), 
                days=2, 
                max_events=12
            )
        except: 
            today_ev = "Нет данных."
        
        return (
            f"📅 СЕЙЧАС: {time_str} (День недели: {now.day_of_week})\n"
            f"TZ: {self.user_tz}\n"
            f"{profile}\n"
            f"{goals}\n"
            f"📆 КАЛЕНДАРЬ (Ближайшие 48ч):{today_ev}"
        )

    @trace_span("agent_run")
    async def run(self, user_text: str, progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None):
        """
        Основная точка входа для обработки сообщения пользователя.
        
        Args:
            user_text: Текст сообщения пользователя
            progress_callback: Асинхронная функция для отправки прогресс-сообщений.
                                Сигнатура: async def callback(status: str, emoji: str) -> None
        """
        
        # Вспомогательная функция для отправки прогресса
        async def report_progress(status: str, emoji: str = "⏳"):
            if progress_callback:
                await progress_callback(status, emoji)
        
        # 0. Сохраняем сообщение пользователя в историю
        await self.memory.add_message({
            "role": "user", 
            "content": user_text,
            "timestamp": pendulum.now().to_iso8601_string()
        })
        
        # 0a. Жёсткий лимит на количество сообщений (для стабильности)
        message_count = await self.memory.get_message_count()
        if message_count >= self.MAX_HISTORY_MESSAGES:
            logger.info(
                f"📊 Много сообщений ({message_count}). Принудительное сжатие..."
            )
            try:
                await self.memory.compress_history(
                    llm_client=self.client,
                    model=self.model,
                    keep_recent=self.HISTORY_KEEP_RECENT
                )
            except Exception as e:
                logger.warning(f"Сжатие истории не удалось: {e}")
        
        # 0b. Автоматическое сжатие истории (по токенам)
        history_tokens = await self.memory.count_history_tokens()
        max_history_tokens = int(
            (self.CONTEXT_WINDOW_TOKENS - self.RESERVED_TOKENS_FOR_RESPONSE) 
            * self.TOKEN_COMPRESSION_THRESHOLD
        )
        
        if history_tokens >= max_history_tokens:
            logger.info(
                f"📊 История: {history_tokens:,} токенов (лимит: {max_history_tokens:,}). Сжимаем..."
            )
            try:
                await self.memory.compress_history(
                    llm_client=self.client,
                    model=self.model,
                    keep_recent=self.HISTORY_KEEP_RECENT
                )
            except Exception as e:
                logger.warning(f"Сжатие истории не удалось: {e}")
        
        # 1. Проверка безопасности
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. ПЕРЕХВАТ СИСТЕМНЫХ КОМАНД СБРОСА
        if user_text.strip() == "/reset_planning":
            await self.memory.set_planning_phase("IDLE")
            deleted_count = await self.memory._clean_planning_artifacts()
            return f"❌ Создание стратегии отменено. Все временные данные удалены ({deleted_count}). Календарь не затронут."
            
        if user_text.strip() == "/reset":
            await self.memory.clear_history()
            await self.memory.set_planning_phase("IDLE")
            return "🧹 Чат очищен."
            
        # 3. Обработка системных событий
        if user_text.startswith("SYSTEM_EVENT:"):
            return await self._handle_chat_mode(user_text, report_progress, intent="CALENDAR")
        
        # 4. Классификация намерения и определение фазы
        intent = await self._classify_intent(user_text)
        current_phase = await self.memory.get_planning_phase()

        # --- ЛОГИКА МАРШРУТИЗАЦИИ ---
        
        # Если мы в процессе планирования, ЛЮБОЕ сообщение (кроме явной отмены) отправляем Стратегу.
        if current_phase != "IDLE":
             await report_progress("🧠 Работаю над стратегией...", "🎯")
             return self._sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))

        # Запуск новой цели -> переход к Стратегу
        if intent == "NEW_GOAL":
            await report_progress("🎯 Запускаю планирование цели...", "🚀")
            await self.memory.set_planning_phase("PHASE_0_INTERVIEW")
            await self.memory.save_fact(f"TEMP_GOAL_CONTEXT: {user_text}", "planning_temp")
            return self._sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))
            
        # Обычный чат / Команды
        extra_instruction = ""
        if intent == "STRATEGY_UPDATE":
            extra_instruction = "\n\nSYSTEM ENFORCEMENT: Пользователь меняет долгосрочные планы. Вызови update_strategy и почисти память от черновиков."
        
        return self.security.sanitize_output(
            await self._handle_chat_mode(user_text + extra_instruction, report_progress, intent=intent)
        )

    async def _handle_chat_mode(
        self, 
        user_text: str, 
        report_progress: Optional[Callable[[str, str], Awaitable[None]]] = None,
        intent: str = "CALENDAR"
    ) -> str:
        """
        Режим 'Умного помощника' с доступом к инструментам.
        
        Args:
            user_text: Текст пользователя
            report_progress: Callback для прогресса
            intent: Классифицированный intent для динамической загрузки инструментов
        """
        context_str = await self._construct_context()
        
        # Загружаем системный промпт из YAML
        system_prompt = get_prompt("core_agent.system_prompt", context=context_str)

        messages = [
            {"role": "system", "content": system_prompt},
        ] + await self.memory.get_recent_history(10) + [{"role": "user", "content": user_text}]
        
        # 💡 Динамическая загрузка инструментов на основе intent
        # Экономит ~60-70% токенов на описание инструментов
        tools = get_tools_for_intent(intent)
        logger.info(f"Intent: {intent} -> загружено {len(tools)} инструментов (вместо {len(IDLE_TOOLS)})")

        turn_count = 0
        max_turns = 10
        
        while turn_count < max_turns:
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=tools, tool_choice="auto"
                )
            except Exception as e: return f"⚠️ Error: {e}"

            ai_msg = response.choices[0].message
            
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Готово."
                await self.memory.add_message({"role": "assistant", "content": content})
                return self._sanitize_html(content)

            messages.append(ai_msg)
            
            # Stuck Detector (Предохранитель от зацикливания)
            if turn_count == 5:
                logger.warning("Agent is stuck loop > 5. Injecting guidance.")
                messages.append({
                    "role": "system", 
                    "content": get_prompt("core_agent.stuck_warning")
                })

            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name
                if not self.security.validate_tool_usage(fn_name):
                    res = "Circuit Breaker Blocked: Too many requests."
                else:
                    args = json.loads(tool.function.arguments)
                    logger.info(f"Tool Call: {fn_name}", extra={"props": args})
                    
                    # 🔄 Прогресс-сообщения для разных инструментов
                    if report_progress:
                        tool_messages = {
                            "list_calendar_events": ("📅 Смотрю календарь...", "🔍"),
                            "create_calendar_event": ("➕ Создаю событие...", "📝"),
                            "update_calendar_event": ("✏️ Обновляю событие...", "🔄"),
                            "delete_calendar_event": ("🗑️ Удаляю событие...", "❌"),
                            "batch_update_schedule": ("📦 Пакетное обновление...", "⚡"),
                            "shift_day_schedule": ("⏰ Сдвигаю расписание...", "🕒"),
                            "find_calendar_slots": ("🔎 Ищу свободное время...", "📅"),
                            "get_health_data": ("📊 Получаю данные здоровья...", "❤️"),
                            "log_nutrition": ("🍽️ Записываю питание...", "🍎"),
                            "save_user_fact": ("🧠 Запоминаю информацию...", "💾"),
                            "get_knowledge_base": ("📚 Ищу в базе знаний...", "🔍"),
                            "list_tasks": ("✅ Загружаю задачи...", "📝"),
                            "create_task": ("➕ Создаю задачу...", "✅"),
                            "update_task": ("✏️ Обновляю задачу...", "🔄"),
                            "schedule_notification": ("🔔 Создаю напоминание...", "⏰"),
                            "consult_health_specialist": ("🧑‍⚕️ Консультируюсь со специалистом...", "🏥"),
                            "get_current_strategy_json": ("🎯 Загружаю стратегию...", "📊"),
                            "update_strategy": ("🎯 Обновляю стратегию...", "🚀"),
                        }
                        if fn_name in tool_messages:
                            msg, emoji = tool_messages[fn_name]
                            await report_progress(msg, emoji)
                    
                    try:
                        if fn_name == "list_calendar_events": res = await list_calendar_events_tool(args)
                        elif fn_name == "create_calendar_event": res = str(await create_calendar_event_tool(args))
                        elif fn_name == "update_calendar_event": res = await update_calendar_event_tool(args)
                        elif fn_name == "delete_calendar_event": res = await delete_calendar_event_tool(args)
                        elif fn_name == "batch_update_schedule": res = await batch_update_schedule_tool(args)
                        elif fn_name == "shift_day_schedule": res = await shift_day_schedule_tool(args)
                        elif fn_name == "resolve_overlaps": res = await resolve_overlaps_tool(args)
                        elif fn_name == "find_calendar_slots": res = await find_calendar_slots_tool(args)
                        elif fn_name == "save_user_fact": res = await save_user_fact_tool(args)
                        elif fn_name == "get_knowledge_base": res = get_knowledge_base_tool(args)
                        elif fn_name == "manage_memory": res = await manage_memory_tool(args)
                        elif fn_name == "forget_topic": res = await forget_topic_tool(args)
                        elif fn_name == "get_health_data": res = str(await get_health_data_tool(args))
                        elif fn_name == "log_nutrition": 
                            nutrition_result = await log_nutrition_tool(args)
                            res = nutrition_result
                            # Добавляем инструкцию для краткого комментария
                            messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
                            messages.append({
                                "role": "system", 
                                "content": "Еда записана. Дай ТОЛЬКО 1 предложение-комментарий (вписывается ли в режим дня). КБЖУ уже показано — НЕ ПОВТОРЯЙ."
                            })
                            try:
                                final_resp = await self._safe_api_call(
                                    model=self.model, messages=messages, max_tokens=100
                                )
                                comment = final_resp.choices[0].message.content.strip()
                            except:
                                comment = ""
                            full_response = f"{nutrition_result}\n\n💬 {comment}" if comment else nutrition_result
                            await self.memory.add_message({"role": "assistant", "content": full_response})
                            return self._sanitize_html(full_response)
                        elif fn_name == "consult_health_specialist": 
                            res = await self.health_coach.run_consultation(args.get("query"), "")
                        elif fn_name == "get_current_strategy_json": res = get_current_strategy_json_tool(args)
                        elif fn_name == "update_strategy": res = update_strategy_tool(args)
                        # Google Tasks
                        elif fn_name == "list_tasks": res = await list_tasks_tool(args)
                        elif fn_name == "create_task": res = await create_task_tool(args)
                        elif fn_name == "update_task": res = await update_task_tool(args)
                        elif fn_name == "delete_task": res = await delete_task_tool(args)
                        elif fn_name == "complete_task": res = await complete_task_tool(args)
                        # Notifications
                        elif fn_name == "schedule_notification": res = await schedule_notification_tool(args)
                        elif fn_name == "list_notifications": res = list_scheduled_notifications_tool(args)
                        elif fn_name == "cancel_notification": res = cancel_notification_tool(args)
                        else: res = f"Unknown Tool: {fn_name}"
                    except Exception as e: 
                        logger.error(f"Tool Execution Error ({fn_name}): {e}")
                        res = f"Error executing {fn_name}: {e}"
                
                messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
            
            turn_count += 1
            
        return "⚠️ Слишком много шагов."

    # Разрешенные HTML-теги для Telegram
    ALLOWED_TAGS = {'b', 'i', 'u', 's', 'code', 'pre', 'a', 'tg-spoiler'}

    def _sanitize_html(self, text: str) -> str:
        """
        Конвертирует Markdown в HTML и валидирует теги для Telegram.
        Использует BeautifulSoup для надежного парсинга HTML.
        """
        if not text:
            return ""
        
        # 0. Удаляем thinking/thought теги (артефакты некоторых моделей)
        text = re.sub(r'^thought:\s*', '', text, flags=re.IGNORECASE | re.MULTILINE)
        text = re.sub(r'^thinking:\s*', '', text, flags=re.IGNORECASE | re.MULTILINE)
        text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<thinking>.*?</thinking>', '', text, flags=re.DOTALL | re.IGNORECASE)
        
        # 1. Очистка галлюцинаций (названия инструментов, лишние ID)
        text = re.sub(r'resolve_overlaps', '', text, flags=re.IGNORECASE)
        text = re.sub(r'shift_day_schedule', '', text, flags=re.IGNORECASE)
        text = re.sub(r'[\[\(]ID:.*?[\]\)]', '', text, flags=re.IGNORECASE)
        
        # 2. Markdown -> HTML конвертация
        text = re.sub(r'^\s*[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)  # Убираем hr
        text = re.sub(r'^\s*#{1,6}\s+(.*?)\s*$', r'\n<b>\1</b>', text, flags=re.MULTILINE)  # Заголовки
        text = re.sub(r'^\s*[\-\*]\s+', '• ', text, flags=re.MULTILINE)  # Списки
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', text)  # Bold
        text = re.sub(r'(?<!\*)\*(.*?)\*(?!\*)', r'<i>\1</i>', text)  # Italic
        text = re.sub(r'\n{3,}', '\n\n', text)  # Убираем лишние переносы
        
        # 3. Валидация HTML через BeautifulSoup
        text = self._fix_html_tags(text)
        
        return text.strip()
    
    def _fix_html_tags(self, text: str) -> str:
        """
        Удаляет невалидные теги и исправляет вложенность с помощью BeautifulSoup.
        Оставляет только разрешенные в Telegram теги.
        """
        try:
            soup = BeautifulSoup(text, 'html.parser')
            
            # Рекурсивно обрабатываем все теги
            for tag in soup.find_all(True):  # True = все теги
                if tag.name not in self.ALLOWED_TAGS:
                    # Заменяем неразрешенный тег его содержимым (unwrap)
                    tag.unwrap()
                else:
                    # Для разрешенных тегов: удаляем все атрибуты кроме href для <a>
                    if tag.name == 'a':
                        # Оставляем только href
                        allowed_attrs = {'href': tag.get('href')} if tag.get('href') else {}
                        tag.attrs = allowed_attrs
                    else:
                        # Удаляем все атрибуты
                        tag.attrs = {}
            
            # Преобразуем обратно в строку
            # decode_contents() возвращает содержимое без внешнего тега
            result = soup.decode_contents()
            
            return result
            
        except Exception as e:
            # Если парсинг не удался, возвращаем текст без HTML
            logger.warning(f"HTML parsing failed: {e}")
            return self.strip_html(text)
    
    @staticmethod
    def strip_html(text: str) -> str:
        """Удаляет все HTML-теги для fallback plain text отправки."""
        if not text: return ""
        return re.sub(r'<[^>]+>', '', text)