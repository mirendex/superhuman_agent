"""
ToolExecutor - tool execution engine.

Responsible for mapping function names to implementations and running them.
Keeps LifeOSAgent._handle_chat_mode free from bulky if/elif chains.

Usage:
    executor = ToolExecutor(health_coach=health_coach)
    result = await executor.execute("list_calendar_events", {"date": "2026-01-15"})
"""

from typing import Any, Dict, Optional, Callable, Awaitable, TYPE_CHECKING

from src.infrastructure.telemetry import logger
from src.infrastructure.container import get_container

# Import all tool functions
from src.tools.calendar_tools import (
    list_calendar_events_tool,
    create_calendar_event_tool,
    update_calendar_event_tool,
    delete_calendar_event_tool,
    batch_update_schedule_tool,
    shift_day_schedule_tool,
    find_calendar_slots_tool,
    evaluate_schedule_drain_tool,
    # Tasks API
    list_tasks_tool,
    create_task_tool,
    update_task_tool,
    delete_task_tool,
    complete_task_tool,
    create_subtask_tool,
    list_subtasks_tool,
    move_task_tool,
)
from src.tools.planning_tools import (
    get_current_strategy_json_tool,
    update_strategy_tool,
)
from src.tools.profile_tools import (
    update_user_profile_tool,
    save_user_fact_tool,
    get_knowledge_base_tool,
    manage_memory_tool,
    forget_topic_tool,
)
from src.tools.health_tools import get_health_data_tool, log_nutrition_tool, log_subjective_energy_tool
from src.tools.notification_tools import (
    schedule_notification_tool,
    list_scheduled_notifications_tool,
    cancel_notification_tool,
    schedule_checkin_tool,
)
from src.tools.checkin_tools import (
    list_checkins_tool,
    create_checkin_tool,
    update_checkin_tool,
    delete_checkin_tool,
)

if TYPE_CHECKING:
    from src.protocols import HealthCoachProtocol


# UI progress messages
TOOL_PROGRESS_MESSAGES: Dict[str, tuple[str, str]] = {
    "list_calendar_events": ("📅 Checking calendar...", "🔍"),
    "create_calendar_event": ("➕ Creating event...", "📝"),
    "update_calendar_event": ("✏️ Updating event...", "🔄"),
    "delete_calendar_event": ("🗑️ Deleting event...", "❌"),
    "batch_update_schedule": ("📦 Batch update...", "⚡"),
    "shift_day_schedule": ("⏰ Shifting schedule...", "🕒"),
    "find_calendar_slots": ("🔎 Finding free time...", "📅"),
    "get_health_data": ("📊 Fetching health data...", "❤️"),
    "log_nutrition": ("🍽️ Logging nutrition...", "🍎"),
    "save_user_fact": ("🧠 Saving info...", "💾"),
    "get_knowledge_base": ("📚 Searching knowledge base...", "🔍"),
    "list_tasks": ("✅ Loading tasks...", "📝"),
    "create_task": ("➕ Creating task...", "✅"),
    "update_task": ("✏️ Updating task...", "🔄"),
    "schedule_notification": ("🔔 Creating reminder...", "⏰"),
    "consult_health_specialist": ("🧑‍⚕️ Consulting specialist...", "🏥"),
    "get_current_strategy_json": ("🎯 Loading strategy...", "📊"),
    "update_strategy": ("🎯 Updating strategy...", "🚀"),
    "list_checkins": ("⏰ Loading check-ins...", "📋"),
    "create_checkin": ("➕ Creating check-in...", "⏰"),
    "update_checkin": ("✏️ Updating check-in...", "🔄"),
    "delete_checkin": ("🗑️ Deleting check-in...", "❌"),
    # Subtasks
    "create_subtask": ("➕ Creating subtask...", "📋"),
    "list_subtasks": ("📋 Loading subtasks...", "🔍"),
    "move_task": ("🔀 Moving task...", "📦"),
    # Energy
    "evaluate_schedule_drain": ("⚡ Evaluating schedule load...", "📊"),
    "log_subjective_energy": ("📝 Logging energy level...", "🔋"),
}

# Sensitive tools requiring confirmation
SENSITIVE_TOOLS = {
    "create_calendar_event",
    "delete_calendar_event",
    "update_calendar_event",
    "batch_update_schedule",
    "shift_day_schedule",
    "delete_task",
    "create_task",
    "update_task",
    # Subtasks
    "create_subtask",
    "move_task",
    # Local data that can't be restored once deleted
    "forget_topic",
    "delete_checkin",
}

# Tools requiring connected Google integration
GOOGLE_TOOLS = {
    "list_calendar_events",
    "create_calendar_event",
    "update_calendar_event",
    "delete_calendar_event",
    "batch_update_schedule",
    "shift_day_schedule",
    "find_calendar_slots",
    "get_calendar_density",
    "list_tasks",
    "create_task",
    "update_task",
    "delete_task",
    "complete_task",
    "list_task_lists",
    "get_health_data",
    "log_nutrition",
    # Subtasks
    "create_subtask",
    "list_subtasks",
    "move_task",
    # Energy (requires calendar access)
    "evaluate_schedule_drain",
}

class ToolExecutionResult:
    """Tool execution result."""
    
    def __init__(
        self,
        result: str,
        requires_short_response: bool = False,
        short_response_prompt: Optional[str] = None,
        # Human-in-the-Loop fields
        requires_approval: bool = False,
        approval_id: Optional[int] = None
    ):
        self.result = result
        self.requires_short_response = requires_short_response
        self.short_response_prompt = short_response_prompt
        self.requires_approval = requires_approval
        self.approval_id = approval_id

    def __str__(self) -> str:
        return self.result


class ToolExecutor:
    """
    Agent tool executor.

    Centralizes all tool execution and keeps agent code clean.
    Makes extension with new tools straightforward.
    """
    
    def __init__(self, health_coach: Optional["HealthCoachProtocol"] = None):
        """
        Args:
            health_coach: HealthCoach instance for medical consultations.
        """
        self._health_coach = health_coach
        
        # Map tool names to implementations
        # Use wrapper for sync functions
        self._tools: Dict[str, Callable[[Dict[str, Any]], Awaitable[Any]]] = {
            # Calendar
            "list_calendar_events": self._wrap_async(list_calendar_events_tool),
            "create_calendar_event": self._wrap_async(create_calendar_event_tool),
            "update_calendar_event": self._wrap_async(update_calendar_event_tool),
            "delete_calendar_event": self._wrap_async(delete_calendar_event_tool),
            "batch_update_schedule": self._wrap_async(batch_update_schedule_tool),
            "shift_day_schedule": self._wrap_async(shift_day_schedule_tool),
            "find_calendar_slots": self._wrap_async(find_calendar_slots_tool),
            # Tasks
            "list_tasks": self._wrap_async(list_tasks_tool),
            "create_task": self._wrap_async(create_task_tool),
            "update_task": self._wrap_async(update_task_tool),
            "delete_task": self._wrap_async(delete_task_tool),
            "complete_task": self._wrap_async(complete_task_tool),
            # Subtasks
            "create_subtask": self._wrap_async(create_subtask_tool),
            "list_subtasks": self._wrap_async(list_subtasks_tool),
            "move_task": self._wrap_async(move_task_tool),
            # Profile & Memory
            "update_user_profile": self._wrap_async(update_user_profile_tool),
            "save_user_fact": self._wrap_async(save_user_fact_tool),
            "get_knowledge_base": self._wrap_async(get_knowledge_base_tool),
            "manage_memory": self._wrap_async(manage_memory_tool),
            "forget_topic": self._wrap_async(forget_topic_tool),
            # Health
            "get_health_data": self._wrap_async(get_health_data_tool),
            "log_nutrition": self._log_nutrition,  # Special handling
            "log_subjective_energy": self._wrap_async(log_subjective_energy_tool),
            # Energy / Schedule
            "evaluate_schedule_drain": self._wrap_async(evaluate_schedule_drain_tool),
            # Strategy
            "get_current_strategy_json": self._wrap_async(get_current_strategy_json_tool),
            "update_strategy": self._wrap_async(update_strategy_tool),
            # Notifications
            "schedule_notification": self._wrap_async(schedule_notification_tool),
            "list_notifications": self._wrap_sync(list_scheduled_notifications_tool),
            "cancel_notification": self._wrap_sync(cancel_notification_tool),
            "schedule_checkin": self._wrap_async(schedule_checkin_tool),
            # Check-ins (persistent schedules)
            "list_checkins": self._wrap_async(list_checkins_tool),
            "create_checkin": self._wrap_async(create_checkin_tool),
            "update_checkin": self._wrap_async(update_checkin_tool),
            "delete_checkin": self._wrap_async(delete_checkin_tool),
            # Health Specialist
            "consult_health_specialist": self._consult_health_specialist,
        }
    
    @staticmethod
    def _wrap_async(func: Callable) -> Callable:
        async def wrapper(args: Dict[str, Any], **kwargs) -> Any:
            return await func(args, **kwargs)
        return wrapper

    @staticmethod
    def _wrap_sync(func: Callable) -> Callable:
        async def wrapper(args: Dict[str, Any], **kwargs) -> Any:
            return func(args)
        return wrapper
    
    async def _log_nutrition(self, args: Dict[str, Any]) -> ToolExecutionResult:
        """
        Special handler for log_nutrition.
        Returns result with a flag for short follow-up comment.
        """
        result = await log_nutrition_tool(args)
        return ToolExecutionResult(
            result=result,
            requires_short_response=True,
            short_response_prompt=(
                "Food logged. Give ONLY one short comment sentence "
                "(whether it fits the day plan). Calories/macros are already shown — DO NOT repeat."
            )
        )
    
    async def _consult_health_specialist(self, args: Dict[str, Any]) -> str:
        """Consult HealthCoach."""
        if self._health_coach is None:
            raise RuntimeError(
                "HealthCoach not provided to ToolExecutor. "
                "Cannot consult health specialist."
            )
        query = args.get("query", "")
        return await self._health_coach.run_consultation(query, "")
    
    def get_progress_message(self, tool_name: str) -> Optional[tuple[str, str]]:
        """
        Return progress message for a tool (message, emoji).
        Returns None if no message is configured.
        """
        return TOOL_PROGRESS_MESSAGES.get(tool_name)
    
    def is_known_tool(self, tool_name: str) -> bool:
        """Check whether tool name is known."""
        return tool_name in self._tools
    
    async def execute(
        self,
        tool_name: str,
        args: Dict[str, Any],
        bypass_safety: bool = False, # Flag for confirmed-action execution
        batch_id: str | None = None,
    ) -> ToolExecutionResult:
        """
        Execute tool by name.

        Args:
            tool_name: Tool name (e.g. "list_calendar_events")
            args: Tool arguments

        Returns:
            ToolExecutionResult with execution result

        Raises:
            ValueError: If tool is unknown
        """
        if tool_name not in self._tools:
            logger.warning(f"Unknown tool requested: {tool_name}")
            return ToolExecutionResult(result=f"Unknown Tool: {tool_name}")

        # --- GOOGLE AUTH CHECK ---
        if tool_name in GOOGLE_TOOLS:
            container = get_container()
            if container.has_auth_service() and container.auth_service.needs_authorization():
                if container.auth_service.has_pending_auth():
                    return ToolExecutionResult(
                        result=(
                            "🔴 Google is not connected. Complete authorization: "
                            "send code with /authcode YOUR_CODE."
                        )
                    )
                return ToolExecutionResult(
                    result="🔴 Google is not connected. Use /auth to connect."
                )

        # --- HUMAN-IN-THE-LOOP INTERCEPTION ---
        if tool_name in SENSITIVE_TOOLS and not bypass_safety:
            logger.info(f"🛡️ Intercepting sensitive tool: {tool_name}")
            try:
                # 1. Run tool in Dry Run mode (get preview)
                preview_text = await self._tools[tool_name](args, dry_run=True)

                if isinstance(preview_text, str) and (
                    preview_text.startswith("Error") or preview_text.startswith("⚠️")
                ):
                    return ToolExecutionResult(result=str(preview_text))

                # 2. Save draft via Container -> pending_actions_repo
                container = get_container()
                duplicate_id = await container.pending_actions_repo.find_duplicate_action(
                    user_id=container.user_id,
                    tool_name=tool_name,
                    args=args,
                    batch_id=batch_id,
                )
                if duplicate_id:
                    return ToolExecutionResult(
                        result=f"Action Drafted. ID: {duplicate_id}",
                        requires_approval=True,
                        approval_id=duplicate_id,
                    )

                action_id = await container.pending_actions_repo.save_action(
                    user_id=container.user_id,
                    tool_name=tool_name,
                    args=args,
                    preview=str(preview_text),
                    batch_id=batch_id,
                )

                # 3. Return result that requires approval
                return ToolExecutionResult(
                    result=f"Action Drafted. ID: {action_id}",
                    requires_approval=True,
                    approval_id=action_id
                )
            except Exception as e:
                logger.error(f"Error drafting action: {e}")
                return ToolExecutionResult(result=f"Error creating draft: {e}")

        # --- NORMAL EXECUTION ---
        logger.debug(f"⚙️ Tool call: {tool_name} | args={args}")

        try:
            result = await self._tools[tool_name](args)

            if isinstance(result, ToolExecutionResult):
                logger.debug(f"✅ Tool result [{tool_name}]: {str(result.result)[:200]}")
                return result

            logger.debug(f"✅ Tool result [{tool_name}]: {str(result)[:200]}")
            return ToolExecutionResult(result=str(result))

        except Exception as e:
            logger.error(f"Tool Execution Error ({tool_name}): {e}")
            return ToolExecutionResult(result=f"Error executing {tool_name}: {e}")

    @staticmethod
    def is_sensitive_tool(tool_name: str) -> bool:
        return tool_name in SENSITIVE_TOOLS
