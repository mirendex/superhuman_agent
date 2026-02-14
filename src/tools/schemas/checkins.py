# --- ИНСТРУМЕНТЫ УПРАВЛЕНИЯ ЧЕКИНАМИ ---
CHECKIN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_checkins",
            "description": "Показать все запланированные самоактивации (чекины) агента.",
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
            "name": "create_checkin",
            "description": "Создать новое расписание самоактивации агента.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule": {
                        "type": "string",
                        "description": "Расписание (cron строка или текстовое описание)."
                    },
                    "context": {
                        "type": "string",
                        "description": "Инструкция: что агент должен сделать в это время."
                    }
                },
                "required": ["schedule", "context"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_checkin",
            "description": "Удалить запланированный чекин по ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "checkin_id": {
                        "type": "integer",
                        "description": "ID чекина для удаления"
                    }
                },
                "required": ["checkin_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_checkin",
            "description": "Изменить существующий чекин (расписание, контекст, статус).",
            "parameters": {
                "type": "object",
                "properties": {
                    "checkin_id": {
                        "type": "integer",
                        "description": "ID чекина"
                    },
                    "new_schedule": {
                        "type": "string",
                        "description": "Новое расписание (опционально)"
                    },
                    "new_context": {
                        "type": "string",
                        "description": "Новая инструкция (опционально)"
                    },
                    "is_active": {
                        "type": "boolean",
                        "description": "Включить/выключить чекин (опционально)"
                    }
                },
                "required": ["checkin_id"]
            }
        }
    }
]
