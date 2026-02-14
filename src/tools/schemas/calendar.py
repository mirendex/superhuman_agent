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
                    "start_time": {"type": "string", "description": "ISO (YYYY-MM-DDTHH:MM:SS) или YYYY-MM-DD для события на весь день."},
                    "duration_minutes": {"type": "integer", "description": "Длительность (обычно 60). Для YYYY-MM-DD можно не указывать."},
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
                "required": ["summary", "start_time", "color_category"]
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
