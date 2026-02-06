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
