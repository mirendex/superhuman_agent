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
