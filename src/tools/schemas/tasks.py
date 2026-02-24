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
                    "task_id": {"type": "string", "description": "Task ID (full ID from list_tasks)"},
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_subtask",
            "description": (
                "Create a subtask under an existing task. "
                "Use when the user wants to break a task into smaller steps or add a sub-item. "
                "Requires the full parent task ID (from list_tasks). "
                "Always pass parent_task_title from the list_tasks output to avoid an extra network lookup."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "parent_task_id": {
                        "type": "string",
                        "description": "Full task ID of the parent task (get from list_tasks)"
                    },
                    "parent_task_title": {
                        "type": "string",
                        "description": "Title of the parent task (copy from list_tasks output — prevents extra network call)"
                    },
                    "title": {"type": "string", "description": "Subtask title"},
                    "notes": {"type": "string", "description": "Description/notes (optional)"},
                    "due_datetime": {
                        "type": "string",
                        "description": "Exact ISO time: YYYY-MM-DDTHH:MM:SS (optional)"
                    },
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["parent_task_id", "title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_subtasks",
            "description": (
                "List all subtasks of a specific parent task. "
                "Use when the user asks to see sub-items of a task or wants to check progress on subtasks."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "parent_task_id": {
                        "type": "string",
                        "description": "Full task ID of the parent task (get from list_tasks)"
                    },
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["parent_task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "move_task",
            "description": (
                "Move a task: make it a subtask of another task, or promote a subtask to top-level. "
                "Use to restructure task hierarchy. "
                "Omit parent_task_id to make the task top-level."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "Full task ID to move (get from list_tasks)"
                    },
                    "parent_task_id": {
                        "type": "string",
                        "description": (
                            "Full ID of the new parent task (to nest as subtask). "
                            "Omit or set to null to promote to top-level."
                        )
                    },
                    "task_list_name": {"type": "string", "description": "List name (optional)"}
                },
                "required": ["task_id"]
            }
        }
    },
]
