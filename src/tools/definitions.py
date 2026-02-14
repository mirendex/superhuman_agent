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
    Динамически собирает список инструментов на основе intent.

    Это экономит ~60-70% токенов на описание инструментов:
    - Вместо ~4000 токенов (все 20+ инструментов)
    - Отправляем ~1200-1500 токенов (BASE + 1 категория)

    Args:
        intent: Классифицированный intent пользователя

    Returns:
        Список инструментов для данного intent
    """
    # Базовые инструменты всегда доступны
    tools = BASE_TOOLS.copy()

    # Добавляем специфические инструменты по intent
    if intent in ("CALENDAR", "COMMAND"):
        # Календарь — самый частый кейс, включаем полностью
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)  # Задачи часто связаны с календарём
        tools.extend(CHECKIN_TOOLS)

    elif intent == "HEALTH":
        tools.extend(HEALTH_TOOLS)
        tools.extend(MEMORY_TOOLS)  # <--- Теперь агент сможет вызывать update_user_profile

    elif intent == "TASKS":
        tools.extend(TASKS_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # Только просмотр и поиск слотов

    elif intent == "NOTIFICATIONS":
        tools.extend(NOTIFICATIONS_TOOLS)

    elif intent == "STRATEGY_UPDATE":
        tools.extend(STRATEGY_TOOLS)
        tools.extend(CALENDAR_TOOLS[:2])  # Для контекста

    elif intent == "MEMORY":
        tools.extend(MEMORY_TOOLS)

    elif intent == "CONFIGURATION":
        tools.extend(CHECKIN_TOOLS)

    elif intent == "CHAT":
        # Для простого чата — минимальный набор
        # Но добавим возможность сохранить факт (уже в BASE)
        pass

    else:
        # Fallback: COMMAND или неизвестный intent — даём календарь + задачи
        tools.extend(CALENDAR_TOOLS)
        tools.extend(TASKS_TOOLS)
        tools.extend(CHECKIN_TOOLS)

    return tools


# Для обратной совместимости (если где-то используется IDLE_TOOLS напрямую)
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
