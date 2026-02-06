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
