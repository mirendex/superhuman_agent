# --- HEALTH TOOLS ---
HEALTH_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_health_data",
            "description": "Get health data: steps, sleep, heart rate/recovery, weight, or energy score.",
            "parameters": {
                "type": "object",
                "properties": {
                    "metric_type": {"type": "string", "enum": ["steps", "sleep", "recovery", "weight", "calories", "energy"]},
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
            "description": "Log food (calories and macros) into Google Fit. Use this for nutrition logging.",
            "parameters": {
                "type": "object",
                "properties": {
                    "food_item_name": {"type": "string", "description": "Dish name"},
                    "calories": {"type": "integer", "description": "Calories"},
                    "protein": {"type": "integer", "description": "Protein (g)"},
                    "fat": {"type": "integer", "description": "Fat (g)"},
                    "carbs": {"type": "integer", "description": "Carbs (g)"},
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
            "description": "Ask the health specialist (Health Coach). USE ONLY for medical/health questions, NOT for food logging.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"}
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "log_subjective_energy",
            "description": "Record user's subjective energy level at any point during the day. Call this when user rates their energy or answers the evening energy question.",
            "parameters": {
                "type": "object",
                "properties": {
                    "score": {"type": "integer", "description": "Energy level from 1 (exhausted) to 5 (full of energy)", "minimum": 1, "maximum": 5},
                    "notes": {"type": "string", "description": "Optional notes about how the user feels"}
                },
                "required": ["score"]
            }
        }
    },
]
