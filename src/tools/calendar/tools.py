"""
Async tool wrapper functions for calendar and tasks operations.

Each function is a thin adapter that instantiates the appropriate manager
(singleton) and delegates to it. This layer keeps the ToolExecutor clean
and provides a stable public API surface used by executor.py.
"""
from __future__ import annotations

from src.tools.calendar.manager import GoogleCalendarManager
from src.tools.calendar.tasks_manager import GoogleTasksManager


# ---------------------------------------------------------------------------
# Calendar tools
# ---------------------------------------------------------------------------

async def list_calendar_events_tool(args: dict) -> str:
    return await GoogleCalendarManager().list_events(
        args.get("date"), args.get("days", 7)
    )


async def create_calendar_event_tool(args: dict, **kwargs) -> str:
    return await GoogleCalendarManager().create_event(args, **kwargs)


async def find_calendar_slots_tool(args: dict) -> str:
    return await GoogleCalendarManager().find_slots(args)


async def get_calendar_density_tool(args: dict) -> str:
    return await GoogleCalendarManager().get_week_density(args.get("date"))


async def update_calendar_event_tool(args: dict, **kwargs) -> str:
    return await GoogleCalendarManager().update_event(args, **kwargs)


async def delete_calendar_event_tool(args: dict, **kwargs) -> str:
    return await GoogleCalendarManager().delete_event(args, **kwargs)


async def batch_update_schedule_tool(args: dict) -> str:
    return await GoogleCalendarManager().batch_update_events(args)


async def shift_day_schedule_tool(args: dict) -> str:
    return await GoogleCalendarManager().shift_day_tool(args)


async def resolve_overlaps_tool(args: dict) -> str:
    return await GoogleCalendarManager().resolve_overlaps(args)


# ---------------------------------------------------------------------------
# Tasks tools
# ---------------------------------------------------------------------------

async def list_tasks_tool(args: dict) -> str:
    return await GoogleTasksManager().list_tasks(args)


async def create_task_tool(args: dict, **kwargs) -> str:
    return await GoogleTasksManager().create_task(args, **kwargs)


async def update_task_tool(args: dict, **kwargs) -> str:
    return await GoogleTasksManager().update_task(args, **kwargs)


async def delete_task_tool(args: dict, **kwargs) -> str:
    return await GoogleTasksManager().delete_task(args, **kwargs)


async def complete_task_tool(args: dict) -> str:
    return await GoogleTasksManager().complete_task(args)


async def list_task_lists_tool(args: dict) -> str:
    return await GoogleTasksManager().list_task_lists()


# ---------------------------------------------------------------------------
# Subtask tools
# ---------------------------------------------------------------------------

async def create_subtask_tool(args: dict, **kwargs) -> str:
    return await GoogleTasksManager().create_subtask(args, **kwargs)


async def list_subtasks_tool(args: dict) -> str:
    return await GoogleTasksManager().list_subtasks(args)


async def move_task_tool(args: dict, **kwargs) -> str:
    return await GoogleTasksManager().move_task(args, **kwargs)
