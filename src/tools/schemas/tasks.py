# --- TASK TOOLS (Google Tasks) ---
TASKS_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "Show task list (Google Tasks). Use it to view TODO items.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_list_name": {"type": "string", "description": "Task list name (optional, default is primary)"},
                    "show_completed": {"type": "boolean", "description": "Show completed tasks (default false)"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new task. REQUIRED: if user specifies a time (e.g. 'at 15:00'), pass it in due_datetime using ISO format.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Task title"},
                    "notes": {"type": "string", "description": "Description/notes (optional)"},
                    "due_datetime": {"type": "string", "description": "Exact ISO time: YYYY-MM-DDTHH:MM:SS (if user provided a time)"},
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Mark a task as completed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID (get from list_tasks)"},
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Update a task. Use to change title, time, or description.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID"},
                    "title": {"type": "string", "description": "New title (optional)"},
                    "notes": {"type": "string", "description": "New description (optional)"},
                    "due_datetime": {"type": "string", "description": "New exact ISO time: YYYY-MM-DDTHH:MM:SS (optional)"},
                    "completed": {"type": "boolean", "description": "Mark as completed (optional)"},
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_task",
            "description": "Delete a task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task ID"},
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["task_id"]
            }
        }
    },
]
