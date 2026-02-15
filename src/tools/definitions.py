from .schemas import (
    BASE_TOOLS,
    CALENDAR_TOOLS,
    HEALTH_TOOLS,
    TASKS_TOOLS,
    NOTIFICATIONS_TOOLS,
    STRATEGY_TOOLS,
    MEMORY_TOOLS,
    CHECKIN_TOOLS,
)


def get_tools_for_intent(intent: str) -> list:
    """
    Dynamically assemble tool list based on intent.

    This saves ~60-70% of tool-description tokens:
    - Instead of ~4000 tokens (all 20+ tools)
    - Send ~1200-1500 tokens (BASE + 1 category)

    Args:
        intent: Classified user intent

    Returns:
        Tool list for this intent
    """
    # Base tools are always available
    tools = BASE_TOOLS.copy()

    # Add intent-specific tools
    if intent in ("CALENDAR", "COMMAND"):
        # Calendar is the most frequent case; include full set
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)  # Tasks are often tied to calendar
        tools.extend(CHECKIN_TOOLS)

    elif intent == "HEALTH":
        tools.extend(HEALTH_TOOLS)
        tools.extend(MEMORY_TOOLS)  # Agent can now call update_user_profile

    elif intent == "TASKS":
        tools.extend(TASKS_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # Only list and slot search

    elif intent == "NOTIFICATIONS":
        tools.extend(NOTIFICATIONS_TOOLS)

    elif intent == "STRATEGY_UPDATE":
        tools.extend(STRATEGY_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # For context

    elif intent == "MEMORY":
        tools.extend(MEMORY_TOOLS)

    elif intent == "CONFIGURATION":
        tools.extend(CHECKIN_TOOLS)

    elif intent == "CHAT":
        # For simple chat, keep minimal set
        # Save-fact capability already included in BASE
        pass

    else:
        # Fallback: COMMAND or unknown intent -> calendar + tasks
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)
        tools.extend(CHECKIN_TOOLS)

    return tools


# Backward compatibility (if IDLE_TOOLS is used directly)
IDLE_TOOLS = (
    BASE_TOOLS +
    CALENDAR_TOOLS +
    HEALTH_TOOLS +
    TASKS_TOOLS +
    NOTIFICATIONS_TOOLS +
    STRATEGY_TOOLS +
    MEMORY_TOOLS +
    CHECKIN_TOOLS
)
