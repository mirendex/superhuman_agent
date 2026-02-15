# --- BASE TOOLS (always available) ---
BASE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_calendar_events",
            "description": "View the list of events. Use this as the FIRST STEP to understand the day's context.",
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
            "description": "Update profile parameters or SYSTEM SETTINGS (report times).",
            "parameters": {
                "type": "object",
                "properties": {
                    "height": {"type": "integer", "description": "Height in cm"},
                    "weight": {"type": "number", "description": "Weight in kg"},
                    "equipment": {"type": "string", "description": "Equipment list"},
                    "preference_key": {
                        "type": "string",
                        "description": "Setting key. To change evening report time, use 'evening_review_time'."
                    },
                    "preference_val": {
                        "type": "string",
                        "description": "Value. For time use 'HH:MM' format (e.g. '21:00')."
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
            "description": "Save important context (preferences, facts).",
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
            "description": "View all saved facts with their IDs.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
]
