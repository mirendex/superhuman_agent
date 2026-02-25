# --- CALENDAR TOOLS ---
CALENDAR_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "find_calendar_slots",
            "description": "Find free time slots. USE THIS if create_event returns a 'Conflict' error or if the day is heavily loaded.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "duration_minutes": {"type": "integer"},
                    "part_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"]}
                },
                "required": ["date", "duration_minutes"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_event",
            "description": "Create an event. The tool checks overlaps automatically. If an error is returned, do not retry the same time; use find_calendar_slots.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Event title."},
                    "start_time": {"type": "string", "description": "ISO (YYYY-MM-DDTHH:MM:SS) or YYYY-MM-DD for all-day events."},
                    "duration_minutes": {"type": "integer", "description": "Duration (usually 60). Can be omitted for YYYY-MM-DD."},
                    "color_category": {
                        "type": "string",
                        "description": (
                            "CHOOSE CATEGORY MEANINGFULLY:\n"
                            "- 'work': Work, business, IT, programming, learning technologies (AI, Python) for career.\n"
                            "- 'english': English language learning.\n"
                            "- 'sport': Sports, workouts, running, gym (Tangerine).\n"
                            "- 'nutrition': Any meals: breakfast, lunch, dinner, food intake (Basil).\n"
                            "- 'college': ONLY university/college activities (classes, exams, credits).\n"
                            "- 'rest': Rest, entertainment, friend meetups, movies.\n"
                            "- 'chores': Household tasks, shopping, doctors, family errands.\n"
                            "- 'banana': Food and morning routine.\n"
                            "- 'sleep': Sleep.\n"
                            "- 'transport': Commute/travel."
                        ),
                        "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport", "nutrition", "sport"]
                    },
                    "auto_resolve": {
                        "type": "boolean",
                        "description": "If true, automatically shifts time on conflict."
                    }
                },
                "required": ["summary", "start_time", "color_category"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_calendar_event",
            "description": "Edit or RESCHEDULE an event. USE THIS when user asks to move, shift, change time, or rename. Do NOT delete and recreate; just update the event.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "string", "description": "Event ID (get from list_calendar_events)"},
                    "summary": {"type": "string", "description": "New title (optional)"},
                    "start_time": {"type": "string", "description": "New ISO start time (optional)"},
                    "end_time": {"type": "string", "description": "New ISO end time (optional)"},
                    "duration_minutes": {"type": "integer", "description": "New duration (optional)"},
                    "color_category": {"type": "string", "enum": ["work", "english", "college", "rest", "chores", "banana", "sleep", "transport", "nutrition", "sport"]}
                },
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_calendar_event",
            "description": "Delete an event. USE ONLY when user explicitly asks to cancel/delete/remove. DO NOT use for rescheduling (use update_calendar_event).",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "string"}
                },
                "required": ["event_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "shift_day_schedule",
            "description": "EMERGENCY SHIFT: Move ALL events from one day to another date. Use when user asks to move the whole day.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_date": {"type": "string", "description": "Source date (YYYY-MM-DD)"},
                    "target_date": {"type": "string", "description": "Target date (YYYY-MM-DD)"}
                },
                "required": ["source_date", "target_date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "batch_update_schedule",
            "description": "SCHEDULE OPTIMIZATION: Update MANY events in one operation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "moves": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "event_id": {"type": "string"},
                                "new_start_time": {"type": "string", "description": "ISO format"},
                                "new_end_time": {"type": "string", "description": "ISO format"}
                            }
                        }
                    }
                },
                "required": ["moves"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "evaluate_schedule_drain",
            "description": "Evaluate predicted cognitive/energy drain of the day's schedule. Returns a drain score 0-100 and reasoning. Use before planning heavy tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "YYYY-MM-DD or 'today'"}
                },
                "required": ["date"]
            }
        }
    },
]
