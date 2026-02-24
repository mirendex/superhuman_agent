# --- CHECK-IN MANAGEMENT TOOLS ---
CHECKIN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_checkins",
            "description": "Show all scheduled agent self-activation check-ins.",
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
            "name": "create_checkin",
            "description": "Create a new recurring self-activation schedule for the agent. Returns the current list of check-ins alongside the result so you can see what already exists.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule": {
                        "type": "string",
                        "description": "Schedule (cron expression or plain text description)."
                    },
                    "context": {
                        "type": "string",
                        "description": "Instruction describing what the agent should do at trigger time."
                    }
                },
                "required": ["schedule", "context"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_checkin",
            "description": "Delete a scheduled check-in by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "checkin_id": {
                        "type": "integer",
                        "description": "Check-in ID to delete"
                    }
                },
                "required": ["checkin_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_checkin",
            "description": "Update an existing check-in (schedule, context, status).",
            "parameters": {
                "type": "object",
                "properties": {
                    "checkin_id": {
                        "type": "integer",
                        "description": "Check-in ID"
                    },
                    "new_schedule": {
                        "type": "string",
                        "description": "New schedule (optional)"
                    },
                    "new_context": {
                        "type": "string",
                        "description": "New instruction (optional)"
                    },
                    "is_active": {
                        "type": "boolean",
                        "description": "Enable/disable the check-in (optional)"
                    }
                },
                "required": ["checkin_id"]
            }
        }
    }
]
