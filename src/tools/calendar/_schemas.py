"""
Pydantic schemas and shared constants for calendar and tasks tools.

Kept in a single module so every other module imports from one place,
and LLM-facing tool definitions stay in sync with the validation layer.
"""
from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Google Calendar colorId mapping (see Calendar API docs)
COLOR_MAP: Dict[str, str] = {
    "sleep":     "1",   # Lavender
    "rest":      "2",   # Sage
    "english":   "3",   # Grape
    "chores":    "4",   # Flamingo
    "banana":    "5",   # Banana
    "sport":     "6",   # Tangerine
    "college":   "7",   # Peacock
    "transport": "8",   # Graphite
    "work":      "9",   # Blueberry
    "nutrition": "10",  # Basil
}

#: Design-system emoji per category (also used for event icon derivation)
CATEGORY_EMOJI: Dict[str, str] = {
    "work":      "👔",
    "english":   "🇬🇧",
    "college":   "🎓",
    "rest":      "🍿",
    "chores":    "🏠",
    "banana":    "🍌",
    "nutrition": "🍏",
    "sport":     "🏃",
    "sleep":     "💤",
    "transport": "🚗",
    "unknown":   "📌",
}

#: Shared Literal used in both Pydantic schemas and tool JSON definitions
CategoryType = Literal[
    "work", "english", "college", "rest", "chores",
    "banana", "sleep", "transport", "nutrition", "sport",
]

# ---------------------------------------------------------------------------
# Calendar schemas
# ---------------------------------------------------------------------------

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Event title")
    start_time: str = Field(
        ..., description="ISO: YYYY-MM-DDTHH:MM:SS or YYYY-MM-DD (all-day)"
    )
    duration_minutes: Optional[int] = Field(
        None, description="Duration in minutes. Defaults to 60 if omitted."
    )
    color_category: CategoryType = Field(
        "work",
        description=(
            "Category: work, english, college, rest, chores, "
            "banana, sleep, transport, nutrition, sport"
        ),
    )
    auto_resolve: bool = Field(
        True, description="Automatically search for an alternative slot on conflict."
    )


class FindSlotsSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    duration_minutes: int = Field(..., description="Required duration in minutes")
    part_of_day: Literal["morning", "afternoon", "evening", "any"] = Field(
        "any",
        description="morning (6-12), afternoon (12-18), evening (18-23), any",
    )


class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="Event ID")


class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="Event ID")
    summary: Optional[str] = Field(None, description="New title")
    start_time: Optional[str] = Field(None, description="New start time (ISO)")
    end_time: Optional[str] = Field(None, description="New end time (ISO)")
    duration_minutes: Optional[int] = Field(None, description="New duration in minutes")
    color_category: Optional[CategoryType] = Field(None, description="New category")


class BatchScheduleSchema(BaseModel):
    moves: List[Dict[str, str]] = Field(
        ...,
        description=(
            "List of moves: "
            "[{'event_id': '…', 'new_start_time': 'ISO…', 'new_end_time': 'ISO…'}]"
        ),
    )


class ShiftDaySchema(BaseModel):
    source_date: str = Field(..., description="YYYY-MM-DD — day to move FROM")
    target_date: str = Field(..., description="YYYY-MM-DD — day to move TO")


class OptimizeScheduleSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    buffer_minutes: int = Field(10, description="Minimum gap between tasks in minutes")


# ---------------------------------------------------------------------------
# Tasks schemas
# ---------------------------------------------------------------------------

class CreateTaskSchema(BaseModel):
    title: str = Field(..., description="Task title")
    notes: Optional[str] = Field(None, description="Description / notes")
    due_datetime: Optional[str] = Field(
        None, description="Deadline with time (ISO: YYYY-MM-DDTHH:MM:SS)"
    )
    task_list_name: Optional[str] = Field(
        None, description="Task list name (default: primary list)"
    )


class UpdateTaskSchema(BaseModel):
    task_id: str = Field(..., description="Task ID")
    title: Optional[str] = Field(None, description="New title")
    notes: Optional[str] = Field(None, description="New notes")
    due_datetime: Optional[str] = Field(
        None, description="New deadline with time (ISO: YYYY-MM-DDTHH:MM:SS)"
    )
    completed: Optional[bool] = Field(None, description="Mark as completed")
    task_list_name: Optional[str] = Field(None, description="Task list name")


class DeleteTaskSchema(BaseModel):
    task_id: str = Field(..., description="Task ID")
    task_list_name: Optional[str] = Field(None, description="Task list name")


class ListTasksSchema(BaseModel):
    task_list_name: Optional[str] = Field(
        None, description="Task list name (default: primary)"
    )
    show_completed: bool = Field(False, description="Show completed tasks")


class CreateSubtaskSchema(BaseModel):
    parent_task_id: str = Field(
        ..., description="Full task ID of the parent task (get from list_tasks)"
    )
    parent_task_title: Optional[str] = Field(
        None,
        description="Human-readable title of the parent task (pass it from list_tasks output to avoid an extra network call)",
    )
    title: str = Field(..., description="Subtask title")
    notes: Optional[str] = Field(None, description="Description / notes")
    due_datetime: Optional[str] = Field(
        None, description="Deadline ISO: YYYY-MM-DDTHH:MM:SS"
    )
    task_list_name: Optional[str] = Field(
        None, description="Task list name (default: primary)"
    )


class ListSubtasksSchema(BaseModel):
    parent_task_id: str = Field(
        ..., description="Full task ID of the parent task"
    )
    task_list_name: Optional[str] = Field(
        None, description="Task list name (default: primary)"
    )


class MoveTaskSchema(BaseModel):
    task_id: str = Field(
        ..., description="Full task ID to move (get from list_tasks)"
    )
    parent_task_id: Optional[str] = Field(
        None,
        description=(
            "New parent task ID (makes it a subtask), "
            "or omit / null to promote to top-level"
        ),
    )
    task_list_name: Optional[str] = Field(
        None, description="Task list name (default: primary)"
    )
