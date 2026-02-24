# --- REMINDER TOOLS ---
NOTIFICATIONS_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "schedule_notification",
            "description": "Schedule a simple one-way reminder for the user: water, timer, meeting, medication. Do not use for interactive check-ins. Returns the current list of reminders alongside the result so you can see what already exists.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Reminder text"},
                    "time": {
                        "type": "string",
                        "description": "Time: ISO (2026-01-11T14:30:00) or relative (+2h, +30m, +1d, +1h30m)"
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
            "description": "View the list of scheduled reminders.",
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
            "description": "Cancel a scheduled reminder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "Reminder ID (get from list_notifications)"}
                },
                "required": ["job_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_checkin",
            "description": "IMPORTANT: Use THIS instead of schedule_notification when you promise to personally follow up ('I\'ll ask at 3 PM', 'I\'ll write this evening'). This creates a wake-up task for YOU to start a dialog. Returns the current list of self-wakeups alongside the result so you can see what already exists.",
            "parameters": {
                "type": "object",
                "properties": {
                    "context": {"type": "string", "description": "Your reminder thought. Example: 'Ask how studying went and whether they are ready to code'."},
                    "time": {"type": "string", "description": "Time (ISO or +2h)"}
                },
                "required": ["context", "time"]
            }
        }
    },
]
