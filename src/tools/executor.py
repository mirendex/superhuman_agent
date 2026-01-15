"""
ToolExecutor - Выполнитель инструментов.

Отвечает за маппинг имен функций на их реализации и выполнение.
Разгружает LifeOSAgent._handle_chat_mode от громоздкой логики if/elif.

Использование:
    executor = ToolExecutor(health_coach=health_coach)
    result = await executor.execute("list_calendar_events", {"date": "2026-01-15"})
"""

from typing import Any, Dict, Optional, Callable, Awaitable, TYPE_CHECKING

from src.infrastructure.telemetry import logger

# Импортируем все tool-функции
from src.tools.calendar_tools import (
    list_calendar_events_tool,
    create_calendar_event_tool,
    update_calendar_event_tool,
    delete_calendar_event_tool,
    batch_update_schedule_tool,
    shift_day_schedule_tool,
    resolve_overlaps_tool,
    find_calendar_slots_tool,
    get_calendar_density_tool,
    # Tasks API
    list_tasks_tool,
    create_task_tool,
    update_task_tool,
    delete_task_tool,
    complete_task_tool,
    list_task_lists_tool,
)
from src.tools.planning_tools import (
    get_current_strategy_json_tool,
    update_strategy_tool,
)
from src.tools.profile_tools import (
    save_user_fact_tool,
    get_knowledge_base_tool,
    manage_memory_tool,
    forget_topic_tool,
)
from src.tools.health_tools import get_health_data_tool, log_nutrition_tool
from src.tools.notification_tools import (
    schedule_notification_tool,
    list_scheduled_notifications_tool,
    cancel_notification_tool,
)

if TYPE_CHECKING:
    from src.protocols import HealthCoachProtocol


# Прогресс-сообщения для UI
TOOL_PROGRESS_MESSAGES: Dict[str, tuple[str, str]] = {
    "list_calendar_events": ("📅 Смотрю календарь...", "🔍"),
    "create_calendar_event": ("➕ Создаю событие...", "📝"),
    "update_calendar_event": ("✏️ Обновляю событие...", "🔄"),
    "delete_calendar_event": ("🗑️ Удаляю событие...", "❌"),
    "batch_update_schedule": ("📦 Пакетное обновление...", "⚡"),
    "shift_day_schedule": ("⏰ Сдвигаю расписание...", "🕒"),
    "find_calendar_slots": ("🔎 Ищу свободное время...", "📅"),
    "get_health_data": ("📊 Получаю данные здоровья...", "❤️"),
    "log_nutrition": ("🍽️ Записываю питание...", "🍎"),
    "save_user_fact": ("🧠 Запоминаю информацию...", "💾"),
    "get_knowledge_base": ("📚 Ищу в базе знаний...", "🔍"),
    "list_tasks": ("✅ Загружаю задачи...", "📝"),
    "create_task": ("➕ Создаю задачу...", "✅"),
    "update_task": ("✏️ Обновляю задачу...", "🔄"),
    "schedule_notification": ("🔔 Создаю напоминание...", "⏰"),
    "consult_health_specialist": ("🧑‍⚕️ Консультируюсь со специалистом...", "🏥"),
    "get_current_strategy_json": ("🎯 Загружаю стратегию...", "📊"),
    "update_strategy": ("🎯 Обновляю стратегию...", "🚀"),
}


class ToolExecutionResult:
    """Результат выполнения инструмента."""
    
    def __init__(
        self,
        result: str,
        requires_short_response: bool = False,
        short_response_prompt: Optional[str] = None,
    ):
        self.result = result
        self.requires_short_response = requires_short_response
        self.short_response_prompt = short_response_prompt
    
    def __str__(self) -> str:
        return self.result


class ToolExecutor:
    """
    Исполнитель инструментов агента.
    
    Централизует выполнение всех tool-функций. Убирает из агента
    громоздкий if/elif блок и делает расширение инструментов простым.
    """
    
    def __init__(self, health_coach: Optional["HealthCoachProtocol"] = None):
        """
        Args:
            health_coach: Экземпляр HealthCoach для медицинских консультаций.
        """
        self._health_coach = health_coach
        
        # Маппинг имен инструментов на их реализации
        # Для sync-функций используем обертку
        self._tools: Dict[str, Callable[[Dict[str, Any]], Awaitable[Any]]] = {
            # Calendar
            "list_calendar_events": self._wrap_async(list_calendar_events_tool),
            "create_calendar_event": self._wrap_async(create_calendar_event_tool),
            "update_calendar_event": self._wrap_async(update_calendar_event_tool),
            "delete_calendar_event": self._wrap_async(delete_calendar_event_tool),
            "batch_update_schedule": self._wrap_async(batch_update_schedule_tool),
            "shift_day_schedule": self._wrap_async(shift_day_schedule_tool),
            "resolve_overlaps": self._wrap_async(resolve_overlaps_tool),
            "find_calendar_slots": self._wrap_async(find_calendar_slots_tool),
            # Tasks
            "list_tasks": self._wrap_async(list_tasks_tool),
            "create_task": self._wrap_async(create_task_tool),
            "update_task": self._wrap_async(update_task_tool),
            "delete_task": self._wrap_async(delete_task_tool),
            "complete_task": self._wrap_async(complete_task_tool),
            # Profile & Memory
            "save_user_fact": self._wrap_async(save_user_fact_tool),
            "get_knowledge_base": self._wrap_sync(get_knowledge_base_tool),
            "manage_memory": self._wrap_async(manage_memory_tool),
            "forget_topic": self._wrap_async(forget_topic_tool),
            # Health
            "get_health_data": self._wrap_async(get_health_data_tool),
            "log_nutrition": self._log_nutrition,  # Специальная обработка
            # Strategy
            "get_current_strategy_json": self._wrap_sync(get_current_strategy_json_tool),
            "update_strategy": self._wrap_sync(update_strategy_tool),
            # Notifications
            "schedule_notification": self._wrap_async(schedule_notification_tool),
            "list_notifications": self._wrap_sync(list_scheduled_notifications_tool),
            "cancel_notification": self._wrap_sync(cancel_notification_tool),
            # Health Specialist
            "consult_health_specialist": self._consult_health_specialist,
        }
    
    @staticmethod
    def _wrap_async(func: Callable) -> Callable[[Dict[str, Any]], Awaitable[Any]]:
        """Обертка для async-функций."""
        async def wrapper(args: Dict[str, Any]) -> Any:
            return await func(args)
        return wrapper
    
    @staticmethod
    def _wrap_sync(func: Callable) -> Callable[[Dict[str, Any]], Awaitable[Any]]:
        """Обертка для sync-функций, делает их async-совместимыми."""
        async def wrapper(args: Dict[str, Any]) -> Any:
            return func(args)
        return wrapper
    
    async def _log_nutrition(self, args: Dict[str, Any]) -> ToolExecutionResult:
        """
        Специальный обработчик для log_nutrition.
        Возвращает результат с флагом для короткого комментария.
        """
        result = await log_nutrition_tool(args)
        return ToolExecutionResult(
            result=result,
            requires_short_response=True,
            short_response_prompt=(
                "Еда записана. Дай ТОЛЬКО 1 предложение-комментарий "
                "(вписывается ли в режим дня). КБЖУ уже показано — НЕ ПОВТОРЯЙ."
            )
        )
    
    async def _consult_health_specialist(self, args: Dict[str, Any]) -> str:
        """Консультация с HealthCoach."""
        if self._health_coach is None:
            raise RuntimeError(
                "HealthCoach not provided to ToolExecutor. "
                "Cannot consult health specialist."
            )
        query = args.get("query", "")
        return await self._health_coach.run_consultation(query, "")
    
    def get_progress_message(self, tool_name: str) -> Optional[tuple[str, str]]:
        """
        Возвращает прогресс-сообщение для инструмента (message, emoji).
        Возвращает None если сообщение не определено.
        """
        return TOOL_PROGRESS_MESSAGES.get(tool_name)
    
    def is_known_tool(self, tool_name: str) -> bool:
        """Проверяет, известен ли инструмент."""
        return tool_name in self._tools
    
    async def execute(
        self,
        tool_name: str,
        args: Dict[str, Any],
    ) -> ToolExecutionResult:
        """
        Выполняет инструмент по имени.
        
        Args:
            tool_name: Имя инструмента (например, "list_calendar_events")
            args: Аргументы инструмента
            
        Returns:
            ToolExecutionResult с результатом выполнения
            
        Raises:
            ValueError: Если инструмент неизвестен
        """
        if tool_name not in self._tools:
            logger.warning(f"Unknown tool requested: {tool_name}")
            return ToolExecutionResult(result=f"Unknown Tool: {tool_name}")
        
        logger.info(f"Tool Execution: {tool_name}", extra={"props": args})
        
        try:
            result = await self._tools[tool_name](args)
            
            # Если результат уже ToolExecutionResult, возвращаем как есть
            if isinstance(result, ToolExecutionResult):
                return result
            
            # Иначе оборачиваем в ToolExecutionResult
            return ToolExecutionResult(result=str(result))
            
        except Exception as e:
            logger.error(f"Tool Execution Error ({tool_name}): {e}")
            return ToolExecutionResult(result=f"Error executing {tool_name}: {e}")
