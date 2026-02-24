"""
src.tools.calendar — public package API.

Import from this package or directly from `src.tools.calendar_tools`
(backward-compatibility shim).
"""
from src.tools.calendar._base import BaseGoogleManager, _NullService
from src.tools.calendar._schemas import (
    CATEGORY_EMOJI,
    CategoryType,
    COLOR_MAP,
    BatchScheduleSchema,
    CalendarEventSchema,
    CreateSubtaskSchema,
    CreateTaskSchema,
    DeleteEventSchema,
    DeleteTaskSchema,
    FindSlotsSchema,
    ListSubtasksSchema,
    ListTasksSchema,
    MoveTaskSchema,
    OptimizeScheduleSchema,
    ShiftDaySchema,
    UpdateEventSchema,
    UpdateTaskSchema,
)
from src.tools.calendar._formatting import (
    format_event_line,
    get_event_icon,
    get_event_status,
)
from src.tools.calendar.manager import GoogleCalendarManager
from src.tools.calendar.tasks_manager import GoogleTasksManager
from src.tools.calendar.tools import (
    batch_update_schedule_tool,
    complete_task_tool,
    create_calendar_event_tool,
    create_subtask_tool,
    create_task_tool,
    delete_calendar_event_tool,
    delete_task_tool,
    find_calendar_slots_tool,
    get_calendar_density_tool,
    list_calendar_events_tool,
    list_subtasks_tool,
    list_task_lists_tool,
    list_tasks_tool,
    move_task_tool,
    resolve_overlaps_tool,
    shift_day_schedule_tool,
    update_calendar_event_tool,
    update_task_tool,
)

__all__ = [
    # Base
    "BaseGoogleManager",
    "_NullService",
    # Schemas & constants
    "CATEGORY_EMOJI",
    "CategoryType",
    "COLOR_MAP",
    "BatchScheduleSchema",
    "CalendarEventSchema",
    "CreateSubtaskSchema",
    "CreateTaskSchema",
    "DeleteEventSchema",
    "DeleteTaskSchema",
    "FindSlotsSchema",
    "ListSubtasksSchema",
    "ListTasksSchema",
    "MoveTaskSchema",
    "OptimizeScheduleSchema",
    "ShiftDaySchema",
    "UpdateEventSchema",
    "UpdateTaskSchema",
    # Formatting
    "format_event_line",
    "get_event_icon",
    "get_event_status",
    # Managers
    "GoogleCalendarManager",
    "GoogleTasksManager",
    # Tool wrappers
    "batch_update_schedule_tool",
    "complete_task_tool",
    "create_calendar_event_tool",
    "create_subtask_tool",
    "create_task_tool",
    "delete_calendar_event_tool",
    "delete_task_tool",
    "find_calendar_slots_tool",
    "get_calendar_density_tool",
    "list_calendar_events_tool",
    "list_subtasks_tool",
    "list_task_lists_tool",
    "list_tasks_tool",
    "move_task_tool",
    "resolve_overlaps_tool",
    "shift_day_schedule_tool",
    "update_calendar_event_tool",
    "update_task_tool",
]
