"""Backward-compatible re-exports of the calendar package."""

from src.tools.calendar import (  # noqa: F401
    BaseGoogleManager,
    _NullService,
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
    format_event_line,
    get_event_icon,
    get_event_status,
    GoogleCalendarManager,
    GoogleTasksManager,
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

from pydantic import BaseModel, Field
from loguru import logger
import pendulum

from src.utils.structured_llm import get_structured_client
from src.infrastructure.container import get_container


# ── Pydantic schema for LLM-based schedule drain evaluation ──

class ScheduleDrain(BaseModel):
    """LLM-evaluated cognitive/energy drain of a day's schedule."""
    drain_score: int = Field(
        ..., ge=0, le=100,
        description="Predicted drain score 0-100 (0=empty day, 100=brutal overload)"
    )
    reasoning: str = Field(
        ...,
        description="One-paragraph explanation of why the score is this value"
    )


async def evaluate_schedule_drain_tool(args: dict) -> str:
    """
    Evaluate how draining a day's calendar schedule is.

    1. Fetches events for the requested date via list_calendar_events_tool.
    2. Asks LLM (StructuredLLMClient) to rate cognitive load 0-100.
    3. Persists drain_score into EnergyStateRepository.
    4. Returns a human-readable summary.
    """
    date_str = args.get("date", "today")

    # Resolve date
    try:
        container = get_container()
        user_tz = container.user_tz
    except Exception:
        user_tz = "Europe/Berlin"

    if date_str.lower() == "today":
        resolved = pendulum.now(tz=user_tz).format("YYYY-MM-DD")
    else:
        resolved = date_str

    # 1. Fetch calendar events
    events_text = await list_calendar_events_tool({"date": resolved, "days": 1})

    # 2. LLM evaluation
    llm = get_structured_client()
    result = await llm.create(
        response_model=ScheduleDrain,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an expert productivity analyst. "
                    "Given a day's calendar schedule, estimate how cognitively and "
                    "physically draining the day will be on a 0-100 scale.\n\n"
                    "Factors to consider:\n"
                    "- Total hours scheduled\n"
                    "- Back-to-back meetings without breaks\n"
                    "- Context-switching (many different topics)\n"
                    "- Deep work vs shallow meetings\n"
                    "- Late-night or early-morning events\n"
                    "- Overall density and recovery gaps\n\n"
                    "0 = empty day, 30 = light, 50 = moderate, 70 = heavy, 90+ = brutal."
                ),
            },
            {
                "role": "user",
                "content": f"Schedule for {resolved}:\n\n{events_text}",
            },
        ],
        temperature=0.3,
    )

    if result is None:
        return "⚠️ Could not evaluate schedule drain (LLM error)."

    # 3. Persist to DB
    try:
        repo = get_container().energy_state_repo
        await repo.save_metrics(date=resolved, schedule_drain=result.drain_score)
    except Exception as e:
        logger.warning(f"Failed to persist schedule_drain: {e}")

    # 4. Return readable summary
    return (
        f"⚡ Predicted Drain: {result.drain_score}/100.\n"
        f"Reason: {result.reasoning}"
    )
