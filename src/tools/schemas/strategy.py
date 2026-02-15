# --- STRATEGY TOOLS ---
STRATEGY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_current_strategy_json",
            "description": "Read the structure of the current long-term goal.",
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
            "description": "Update the long-term plan.",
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
