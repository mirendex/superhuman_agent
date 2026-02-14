# --- ИНСТРУМЕНТЫ НАПОМИНАНИЙ ---
NOTIFICATIONS_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "schedule_notification",
            "description": "Запланировать простое одностороннее напоминание пользователю (reminder): вода, таймер, встреча, лекарства. Не использовать для интерактивных чек-инов.",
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
