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
