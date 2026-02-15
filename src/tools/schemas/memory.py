# --- MEMORY TOOLS (extended) ---
MEMORY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "manage_memory",
            "description": "Delete or edit a stored user fact.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["delete", "edit"]},
                    "fact_id": {"type": "integer"},
                    "new_text": {"type": "string", "description": "Only for action='edit'"}
                },
                "required": ["action", "fact_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "forget_topic",
            "description": "FULL deletion of knowledge about a topic (if the user no longer wants to pursue it).",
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
