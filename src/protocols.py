"""
Protocol-интерфейсы для Dependency Injection.

Определяют контракты для сервисов без создания циклических зависимостей.
Используйте эти протоколы для type hints вместо конкретных классов.

Пример:
    from src.protocols import MemoryProtocol
    
    class LifeOSAgent:
        def __init__(self, memory: MemoryProtocol):
            self._memory = memory
"""

from typing import Protocol, Dict, List, Any, Optional, Callable, Awaitable, runtime_checkable

from src.database.dto import TextResult, FactsListDTO


@runtime_checkable
class EmbeddingProtocol(Protocol):
    """Протокол для сервиса эмбеддингов."""

    async def get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """Получить эмбеддинг текста."""
        ...


@runtime_checkable
class MemoryProtocol(Protocol):
    """
    Протокол для AgentMemory.
    Определяет минимальный контракт для работы с памятью агента.
    """
    
    async def compress_history(
        self, 
        llm_client: Any, 
        model: str, 
        keep_recent: int = 4
    ) -> bool:
        """Сжать историю с помощью LLM."""
        ...
    
    async def get_profile_str(self) -> TextResult:
        """Получить профиль пользователя как строку."""
        ...
    
    async def get_active_goals_context(self) -> TextResult:
        """Получить контекст активных целей."""
        ...
    
    async def save_fact(self, text: str, category: str = "general") -> None:
        """Сохранить факт о пользователе."""
        ...
    
    async def search_relevant_facts(
        self,
        query: str,
        limit: int = 5,
        category_filter: Optional[str] = None,
        min_score: float = 0.3,
    ) -> TextResult:
        """Найти релевантные факты по запросу."""
        ...

    async def get_all_facts_with_ids(self, limit: int = 50) -> FactsListDTO:
        """Получить все факты с ID."""
        ...

    async def delete_fact(self, fact_id: int) -> TextResult:
        """Удалить факт по ID."""
        ...

    async def edit_fact(self, fact_id: int, new_text: str) -> TextResult:
        """Редактировать факт по ID."""
        ...

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> TextResult:
        """Удалить факты по теме."""
        ...

    async def get_month_reviews(self) -> TextResult:
        """Получить обзоры за месяц."""
        ...


@runtime_checkable
class HealthCoachProtocol(Protocol):
    """
    Протокол для HealthCoachAgent.
    Определяет контракт для медицинских консультаций.
    """
    
    async def run_consultation(self, query: str, context_data: str = "") -> str:
        """
        Провести медицинскую консультацию.
        
        Args:
            query: Вопрос пользователя
            context_data: Дополнительный контекст
            
        Returns:
            Ответ Health Coach
        """
        ...
    
    async def audit_plan(self, plan_text: str) -> str:
        """
        Аудит плана с медицинской точки зрения.
        
        Args:
            plan_text: Текст плана для проверки
            
        Returns:
            Результат аудита
        """
        ...


@runtime_checkable
class StrategistProtocol(Protocol):
    """
    Протокол для StrategistAgent.
    Определяет контракт для стратегического планирования.
    """
    
    async def run_conversation(
        self, 
        user_text: str, 
        progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None
    ) -> str:
        """
        Основной метод диалога со стратегом.
        
        Args:
            user_text: Сообщение пользователя
            progress_callback: Опциональный callback для прогресса
            
        Returns:
            Ответ стратега
        """
        ...


@runtime_checkable
class BotProtocol(Protocol):
    """
    Протокол для Telegram Bot.
    Минимальный контракт для отправки сообщений.
    """
    
    async def send_message(
        self, 
        chat_id: int, 
        text: str, 
        **kwargs
    ) -> Any:
        """Отправить сообщение пользователю."""
        ...
    
    async def send_chat_action(
        self, 
        chat_id: int, 
        action: str
    ) -> Any:
        """Отправить действие (typing, upload_photo, etc.)."""
        ...


@runtime_checkable
class SchedulerProtocol(Protocol):
    """
    Протокол для APScheduler.
    Минимальный контракт для планирования задач.
    """
    
    def add_job(
        self, 
        func: Callable, 
        trigger: Any = None, 
        **kwargs
    ) -> Any:
        """Добавить задачу в планировщик."""
        ...
    
    def remove_job(self, job_id: str) -> None:
        """Удалить задачу из планировщика."""
        ...
    
    def get_jobs(self) -> List[Any]:
        """Получить список всех задач."""
        ...


@runtime_checkable
class NotificationServiceProtocol(Protocol):
    """
    Протокол для NotificationService.
    Контракт для работы с напоминаниями.
    """
    
    async def schedule(self, message: str, time: str) -> str:
        """Запланировать напоминание."""
        ...
    
    def list_scheduled(self) -> List[Dict[str, Any]]:
        """Получить список запланированных напоминаний."""
        ...
    
    def cancel(self, job_id: str) -> bool:
        """Отменить напоминание."""
        ...
