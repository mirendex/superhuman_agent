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
