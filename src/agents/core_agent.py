import os
import json
import re
import html
import asyncio
import pendulum
from typing import Optional, Callable, Awaitable, TYPE_CHECKING
from bs4 import BeautifulSoup, NavigableString
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.infrastructure.telemetry import logger, trace_span
from src.infrastructure.security import SecurityGuardrails
from src.infrastructure.container import get_container, ServiceContainer
from src.prompts import get_prompt
from src.tools.calendar_tools import GoogleCalendarManager
from src.tools.executor import ToolExecutor

# Используем Protocol для type hints - избегаем циклических импортов
if TYPE_CHECKING:
    from src.protocols import (
        MemoryProtocol,
        HealthCoachProtocol,
        StrategistProtocol,
    )
    from src.database.repositories import (
        MessagesRepository,
        PendingActionsRepository,
        SystemStateRepository,
        FactsRepository,
    )
    from src.services.token_service import TokenService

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
            "name": "update_user_profile",
            "description": "Обновить параметры профиля или НАСТРОЙКИ СИСТЕМЫ (время отчетов).",
            "parameters": {
                "type": "object",
                "properties": {
                    "height": {"type": "integer", "description": "Рост в см"},
                    "weight": {"type": "number", "description": "Вес в кг"},
                    "equipment": {"type": "string", "description": "Список оборудования"},
                    "preference_key": {
                        "type": "string", 
                        "description": "Ключ настройки. Для изменения времени вечернего отчета используй 'evening_review_time'."
                    },
                    "preference_val": {
                        "type": "string", 
                        "description": "Значение. Для времени используй формат 'HH:MM' (например '21:00')."
                    }
                },
                "required": []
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
                            "- 'sport': Спорт, тренировки, бег, зал (Tangerine).\n"
                            "- 'nutrition': Любая еда, завтраки, ужины, приемы пищи (Basil).\n"
                            "- 'college': ТОЛЬКО Университет/Колледж (пары, экзамены, зачеты).\n"
                            "- 'rest': Отдых, развлечения, встречи с друзьями, кино.\n"
                            "- 'chores': Бытовые дела, магазины, врачи, семья.\n"
                            "- 'banana': Еда, утренняя рутина.\n"
                            "- 'sleep': Сон.\n"
                            "- 'transport': Дорога."
                        ),
                        "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport", "nutrition", "sport"]
                    },
                    "auto_resolve": {
                        "type": "boolean",
                        "description": "Если true, при конфликте сдвинет время."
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
            "description": "Изменить или ПЕРЕНЕСТИ событие. ИСПОЛЬЗУЙ ЭТО, когда пользователь просит 'перенести', 'сдвинуть', 'поменять время' или 'переименовать'. НЕ удаляй событие, чтобы создать новое — просто обнови время.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "string", "description": "ID события (возьми из list_calendar_events)"},
                    "summary": {"type": "string", "description": "Новое название (опционально)"},
                    "start_time": {"type": "string", "description": "Новое время ISO (опционально)"},
                    "end_time": {"type": "string", "description": "Новое время окончания ISO (опционально)"},
                    "duration_minutes": {"type": "integer", "description": "Новая длительность (опционально)"},
                    "color_category": {"type": "string", "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport", "nutrition", "sport"]}
                },
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_calendar_event",
            "description": "Удалить событие. ИСПОЛЬЗУЙ ТОЛЬКО если пользователь просит 'отменить', 'удалить' или 'убрать'. ЗАПРЕЩЕНО использовать для переноса времени (используй update_calendar_event).",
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
                    "task_list_name": {"type": "string", "description": "Имя списка задач (опционально, по умолчанию основной)"},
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
            "description": "Создать новую задачу. ОБЯЗАТЕЛЬНО: Если пользователь указал время (например 'в 15:00'), передай его в due_datetime в формате ISO.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Название задачи"},
                    "notes": {"type": "string", "description": "Описание/заметки (опционально)"},
                    "due_datetime": {"type": "string", "description": "Точное время ISO: YYYY-MM-DDTHH:MM:SS (если пользователь указал время)"},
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
            "description": "Изменить задачу. Используй для изменения названия, времени или описания.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "ID задачи"},
                    "title": {"type": "string", "description": "Новое название (опционально)"},
                    "notes": {"type": "string", "description": "Новое описание (опционально)"},
                    "due_datetime": {"type": "string", "description": "Новое точное время ISO: YYYY-MM-DDTHH:MM:SS (опционально)"},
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
    {
        "type": "function",
        "function": {
            "name": "schedule_checkin",
            "description": "ВАЖНО: Используй ЭТО вместо schedule_notification, когда ты обещаешь сам проверить что-то ('Я спрошу в 15:00', 'Напишу вечером'). Это ставит ТЕБЕ задачу проснуться и начать диалог.",
            "parameters": {
                "type": "object",
                "properties": {
                    "context": {"type": "string", "description": "Твоя мысль-напоминание. Например: 'Спроси, как прошла учеба и готов ли он к коду'."},
                    "time": {"type": "string", "description": "Время (ISO или +2h)"}
                },
                "required": ["context", "time"]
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
        tools.extend(MEMORY_TOOLS)  # <--- Теперь агент сможет вызывать update_user_profile
        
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
    """
    Основной агент LifeOS.
    
    Принимает зависимости через ServiceContainer. Не создаёт их самостоятельно.
    Если зависимости не внедрены - падает с понятной ошибкой.
    """
    
    # Токен-ориентированное управление историей
    # Агрессивные лимиты для экономии токенов
    CONTEXT_WINDOW_TOKENS = 32_000  # Консервативный лимит для избежания "тупления"
    TOKEN_COMPRESSION_THRESHOLD = 0.30  # Сжимаем рано (при 30% заполнении ~9600 токенов)
    HISTORY_KEEP_RECENT = 4  # Последние 4 сообщения (2 пары user/assistant)
    RESERVED_TOKENS_FOR_RESPONSE = 4_000  # Резерв для ответа модели
    MAX_HISTORY_MESSAGES = 10  # Жёсткий лимит (было 15)
    
    # Фоновое сжатие истории
    _compression_lock: asyncio.Lock = None  # Инициализируется в __init__
    _compression_task: Optional[asyncio.Task] = None
    
    def __init__(self, container: ServiceContainer):
        """
        Инициализация агента.
        
        Args:
            container: ServiceContainer с зависимостями. ОБЯЗАТЕЛЕН.
            
        Raises:
            ValueError: Если container не передан.
        """
        if container is None:
            raise ValueError(
                "LifeOSAgent requires a ServiceContainer. "
                "Pass container=init_container() from main.py."
            )
        
        self._container = container
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        
        self.calendar_manager = GoogleCalendarManager()
        self.security = SecurityGuardrails()
        
        # ToolExecutor для выполнения инструментов
        # Инициализируется лениво при первом вызове (после полной инициализации контейнера)
        self._tool_executor: Optional[ToolExecutor] = None
        
        # Фоновое сжатие истории (не блокирует ответ пользователю)
        self._compression_lock = asyncio.Lock()
        self._compression_task: Optional[asyncio.Task] = None
        self._compression_needed = False  # Флаг: нужно ли сжатие после ответа
    
    @property
    def memory(self) -> "MemoryProtocol":
        """
        Возвращает Memory из контейнера.
        
        Raises:
            RuntimeError: Если Memory не зарегистрирован в контейнере.
        """
        return self._container.memory

    @property
    def messages_repo(self) -> "MessagesRepository":
        return self._container.messages_repo

    @property
    def pending_actions_repo(self) -> "PendingActionsRepository":
        return self._container.pending_actions_repo

    @property
    def system_state_repo(self) -> "SystemStateRepository":
        return self._container.system_state_repo

    @property
    def facts_repo(self) -> "FactsRepository":
        return self._container.facts_repo

    @property
    def token_service(self) -> "TokenService":
        return self._container.token_service
    
    @property
    def health_coach(self) -> "HealthCoachProtocol":
        """
        Возвращает HealthCoach из контейнера.
        
        Raises:
            RuntimeError: Если HealthCoach не зарегистрирован в контейнере.
        """
        return self._container.health_coach
    
    @property
    def strategist(self) -> "StrategistProtocol":
        """
        Возвращает Strategist из контейнера.
        
        Raises:
            RuntimeError: Если Strategist не зарегистрирован в контейнере.
        """
        return self._container.strategist
    
    @property
    def tool_executor(self) -> ToolExecutor:
        """
        Возвращает ToolExecutor (создаётся лениво при первом обращении).
        """
        if self._tool_executor is None:
            self._tool_executor = ToolExecutor(health_coach=self.health_coach)
        return self._tool_executor

    # ==========================================
    # ФОНОВОЕ СЖАТИЕ ИСТОРИИ (Background Compression)
    # ==========================================
    
    async def _check_compression_needed(self) -> None:
        """
        Быстрая проверка нужно ли сжатие (не блокирует).
        Только устанавливает флаг - сжатие запускается отдельно.
        """
        try:
            message_count = await self.messages_repo.get_message_count()
            if message_count >= self.MAX_HISTORY_MESSAGES:
                self._compression_needed = True
                logger.info(f"📊 История: {message_count} сообщений — сжатие запланировано (фоновое)")
                return
            
            # Проверка по токенам (быстрая операция)
            history_tokens = await self.messages_repo.count_history_tokens(self.token_service.count_tokens)
            max_history_tokens = int(
                (self.CONTEXT_WINDOW_TOKENS - self.RESERVED_TOKENS_FOR_RESPONSE) 
                * self.TOKEN_COMPRESSION_THRESHOLD
            )
            
            if history_tokens >= max_history_tokens:
                self._compression_needed = True
                logger.info(f"📊 История: {history_tokens:,} токенов (лимит: {max_history_tokens:,}) — сжатие запланировано (фоновое)")
        except Exception as e:
            logger.warning(f"Ошибка проверки сжатия: {e}")
    
    async def schedule_background_compression(self) -> None:
        """
        Запускает сжатие истории в фоновом режиме.
        Вызывать ПОСЛЕ отправки ответа пользователю.
        
        Особенности:
        - Не блокирует основной поток
        - Использует lock для предотвращения параллельных сжатий
        - Логирует результат
        """
        if not self._compression_needed:
            return
        
        # Сбрасываем флаг сразу
        self._compression_needed = False
        
        # Если уже есть активная задача сжатия — не запускаем новую
        if self._compression_task and not self._compression_task.done():
            logger.debug("Сжатие уже выполняется, пропускаем")
            return
        
        # Запускаем фоновую задачу
        self._compression_task = asyncio.create_task(
            self._do_background_compression(),
            name="history_compression"
        )
    
    async def _do_background_compression(self) -> None:
        """
        Выполняет сжатие истории (внутренний метод).
        Использует lock для thread-safety.
        """
        async with self._compression_lock:
            try:
                logger.info("🗜️ Запуск фонового сжатия истории...")
                start_time = asyncio.get_event_loop().time()
                
                success = await self.memory.compress_history(
                    llm_client=self.client,
                    model=self.model,
                    keep_recent=self.HISTORY_KEEP_RECENT
                )
                
                elapsed = asyncio.get_event_loop().time() - start_time
                
                if success:
                    logger.info(f"✅ Фоновое сжатие завершено за {elapsed:.1f}с")
                else:
                    logger.debug(f"Сжатие не требуется (мало сообщений)")
                    
            except Exception as e:
                logger.warning(f"❌ Ошибка фонового сжатия: {e}")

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

    # --- ОБНОВЛЕННЫЙ МЕТОД В КЛАССЕ LifeOSAgent ---
    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        
        # 1. Загружаем данные параллельно
        profile_task = self.memory.get_profile_str()
        goals_task = self.memory.get_active_goals_context()
        summary_task = self.memory.get_last_conversation_summary() # <--- Читаем сводку
        
        profile, goals, summary = await asyncio.gather(profile_task, goals_task, summary_task)
        
        if 0 <= now.hour < 5: part_of_day = "ГЛУБОКАЯ НОЧЬ"
        elif 5 <= now.hour < 12: part_of_day = "УТРО"
        elif 12 <= now.hour < 18: part_of_day = "ДЕНЬ"
        elif 18 <= now.hour < 23: part_of_day = "ВЕЧЕР"
        else: part_of_day = "НОЧЬ"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            today_ev = await self.calendar_manager.get_compact_events(
                now.to_date_string(), 
                days=2, 
                max_events=12
            )
        except: 
            today_ev = "Нет данных."
        
        # 2. Собираем контекст. Сводку ставим высоко, чтобы задать предысторию.
        context_parts = [
            f"📅 СЕЙЧАС: {time_str} (День недели: {now.format('dddd', locale='ru')})",
            f"TZ: {self.user_tz}",
            summary.text,      # <--- Вставляем "РАНЕЕ В ДИАЛОГЕ"
            profile.text,
            goals.text,
            f"📆 КАЛЕНДАРЬ (Ближайшие 48ч):{today_ev}"
        ]
        
        return "\n".join([p for p in context_parts if p])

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
        await self.messages_repo.add_message({
            "role": "user", 
            "content": user_text,
            "timestamp": pendulum.now().to_iso8601_string()
        })
        
        # 0a. Проверяем нужно ли фоновое сжатие (БЕЗ БЛОКИРОВКИ)
        # Сжатие будет выполнено ПОСЛЕ ответа пользователю через schedule_background_compression()
        await self._check_compression_needed()
        
        # 1. Проверка безопасности
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. ПЕРЕХВАТ СИСТЕМНЫХ КОМАНД СБРОСА
        if user_text.strip() == "/reset_planning":
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            deleted_count = await self.facts_repo.delete_planning_artifacts()
            return f"❌ Создание стратегии отменено. Все временные данные удалены ({deleted_count}). Календарь не затронут."
            
        if user_text.strip() == "/reset":
            await self.messages_repo.clear_history()
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            return "🧹 Чат очищен."
            
        # 3. Обработка системных событий
        if user_text.startswith("SYSTEM_EVENT:") or user_text.startswith("SYSTEM_WAKEUP:"):  # <--- Добавлено SYSTEM_WAKEUP
            return await self._handle_chat_mode(user_text, report_progress, intent="CALENDAR")
        
        # 4. Классификация намерения и определение фазы
        intent = await self._classify_intent(user_text)
        current_phase = await self.system_state_repo.get_state("planning_phase", "IDLE")

        # --- ЛОГИКА МАРШРУТИЗАЦИИ ---
        
        # Если мы в процессе планирования, ЛЮБОЕ сообщение (кроме явной отмены) отправляем Стратегу.
        if current_phase != "IDLE":
             await report_progress("🧠 Работаю над стратегией...", "🎯")
             return self._sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))

        # Запуск новой цели -> переход к Стратегу
        if intent == "NEW_GOAL":
            await report_progress("🎯 Запускаю планирование цели...", "🚀")
            await self.system_state_repo.set_state("planning_phase", "PHASE_0_INTERVIEW")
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
        ] + await self.messages_repo.get_recent_history(10) + [{"role": "user", "content": user_text}]
        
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
                content, inline_checkins = self._extract_inline_checkins(content)
                for checkin in inline_checkins:
                    try:
                        await self.tool_executor.execute("schedule_checkin", checkin)
                    except Exception as e:
                        logger.warning(f"Inline check-in scheduling failed: {e}")
                await self.messages_repo.add_message({"role": "assistant", "content": content})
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
                    
                    # 🔄 Прогресс-сообщения через ToolExecutor
                    if report_progress:
                        progress_msg = self.tool_executor.get_progress_message(fn_name)
                        if progress_msg:
                            msg, emoji = progress_msg
                            await report_progress(msg, emoji)
                    
                    # ✨ Выполнение через ToolExecutor (вместо громоздкого if/elif)
                    exec_result = await self.tool_executor.execute(fn_name, args)

                    # --- NEW: HANDLE CONFIRMATION REQUEST ---
                    if exec_result.requires_approval:
                        # Прерываем цикл, возвращаем превью и спец. маркер для Main
                        logger.info("⏸️ Stopping agent loop for user confirmation.")

                        container = get_container()
                        action = await container.pending_actions_repo.get_action(exec_result.approval_id)
                        preview = action.preview_text if action else "Draft created."

                        return f"{preview}\n\n[APPROVAL_REQUIRED:{exec_result.approval_id}]"

                    res = exec_result.result
                    
                    # Специальная обработка для log_nutrition (требует короткий комментарий)
                    if exec_result.requires_short_response:
                        messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
                        messages.append({
                            "role": "system", 
                            "content": exec_result.short_response_prompt or ""
                        })
                        try:
                            final_resp = await self._safe_api_call(
                                model=self.model, messages=messages, max_tokens=100
                            )
                            comment = final_resp.choices[0].message.content.strip()
                        except:
                            comment = ""
                        full_response = f"{res}\n\n💬 {comment}" if comment else res
                        await self.messages_repo.add_message({"role": "assistant", "content": full_response})
                        return self._sanitize_html(full_response)
                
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

    def _extract_inline_checkins(self, text: str) -> tuple[str, list[dict]]:
        """
        Извлекает inline-теги чек-инов из текста и возвращает очищенный текст.
        Формат тега: [schedule_checkin(YYYY-MM-DD HH:MM, "контекст")]
        или [scheduled_checkin(...)].
        """
        if not text:
            return text, []

        pattern = re.compile(r"\[(?:schedule|scheduled)_checkin\((.*?)\)\]", re.DOTALL)
        matches = pattern.findall(text)
        if not matches:
            return text, []

        checkins: list[dict] = []
        for inner in matches:
            inner = inner.strip()
            if "," not in inner:
                continue
            time_part, context_part = inner.split(",", 1)
            time_str = time_part.strip().strip("\"").strip("'")
            context_str = context_part.strip().strip("\"").strip("'")
            if time_str and context_str:
                checkins.append({"time": time_str, "context": context_str})

        cleaned_text = pattern.sub("", text)
        cleaned_text = re.sub(r"\n{3,}", "\n\n", cleaned_text).strip()
        return cleaned_text, checkins
    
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