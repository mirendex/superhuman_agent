# --- ИНСТРУМЕНТЫ ЗДОРОВЬЯ ---
HEALTH_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_health_data",
            "description": "Получить данные о здоровье: шаги, сон, пульс, вес.",
            "parameters": {
                "type": "object",
                "properties": {
                    "metric_type": {"type": "string", "enum": ["steps", "sleep", "recovery", "weight", "calories"]},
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
            "description": "Записать еду (КБЖУ) в Google Fit. Используй это для записи питания.",
            "parameters": {
                "type": "object",
                "properties": {
                    "food_item_name": {"type": "string", "description": "Название блюда"},
                    "calories": {"type": "integer", "description": "Калории"},
                    "protein": {"type": "integer", "description": "Белки (г)"},
                    "fat": {"type": "integer", "description": "Жиры (г)"},
                    "carbs": {"type": "integer", "description": "Углеводы (г)"},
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
            "description": "Задать вопрос врачу (Health Coach). ИСПОЛЬЗУЙ ТОЛЬКО для медицинских вопросов, НЕ для записи еды.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"}
                },
                "required": ["query"]
            }
        }
    },
]
