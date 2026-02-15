"""
Protocol interfaces for Dependency Injection.

They define contracts for services without creating cyclic dependencies.
Use these protocols for type hints instead of concrete classes.

Example:
    from src.protocols import MemoryProtocol

    class LifeOSAgent:
        def __init__(self, memory: MemoryProtocol):
            self._memory = memory
"""

from typing import Protocol, Dict, List, Any, Optional, Callable, Awaitable, runtime_checkable

from src.database.dto import TextResult, FactsListDTO


@runtime_checkable
class EmbeddingProtocol(Protocol):
    """Protocol for embedding service."""

    async def get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """Get text embedding."""
        ...


@runtime_checkable
class MemoryProtocol(Protocol):
    """
    Protocol for AgentMemory.
    Defines minimal contract for agent memory operations.
    """
    
    async def compress_history(
        self, 
        llm_client: Any, 
        model: str, 
        keep_recent: int = 4
    ) -> bool:
        """Compress history using an LLM."""
        ...
    
    async def get_profile_str(self) -> TextResult:
        """Get user profile as text."""
        ...
    
    async def get_active_goals_context(self) -> TextResult:
        """Get active goals context."""
        ...
    
    async def save_fact(self, text: str, category: str = "general") -> None:
        """Save a user fact."""
        ...
    
    async def search_relevant_facts(
        self,
        query: str,
        limit: int = 5,
        category_filter: Optional[str] = None,
        min_score: float = 0.3,
    ) -> TextResult:
        """Find relevant facts by query."""
        ...

    async def get_all_facts_with_ids(self, limit: int = 50) -> FactsListDTO:
        """Get all facts with IDs."""
        ...

    async def delete_fact(self, fact_id: int) -> TextResult:
        """Delete fact by ID."""
        ...

    async def edit_fact(self, fact_id: int, new_text: str) -> TextResult:
        """Edit fact by ID."""
        ...

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> TextResult:
        """Delete facts by topic."""
        ...

    async def get_month_reviews(self) -> TextResult:
        """Get monthly reviews."""
        ...


@runtime_checkable
class HealthCoachProtocol(Protocol):
    """
    Protocol for HealthCoachAgent.
    Defines contract for health consultations.
    """
    
    async def run_consultation(self, query: str, context_data: str = "") -> str:
        """
        Run a health consultation.
        
        Args:
            query: User question
            context_data: Additional context
            
        Returns:
            Health Coach response
        """
        ...
    
    async def audit_plan(self, plan_text: str) -> str:
        """
        Audit a plan from health perspective.
        
        Args:
            plan_text: Plan text to review
            
        Returns:
            Audit result
        """
        ...


@runtime_checkable
class StrategistProtocol(Protocol):
    """
    Protocol for StrategistAgent.
    Defines contract for strategic planning.
    """
    
    async def run_conversation(
        self, 
        user_text: str, 
        progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None
    ) -> str:
        """
        Main strategist dialog method.
        
        Args:
            user_text: User message
            progress_callback: Optional progress callback
            
        Returns:
            Strategist response
        """
        ...


@runtime_checkable
class BotProtocol(Protocol):
    """
    Protocol for Telegram Bot.
    Minimal contract for sending messages.
    """
    
    async def send_message(
        self, 
        chat_id: int, 
        text: str, 
        **kwargs
    ) -> Any:
        """Send message to user."""
        ...
    
    async def send_chat_action(
        self, 
        chat_id: int, 
        action: str
    ) -> Any:
        """Send chat action (typing, upload_photo, etc.)."""
        ...


@runtime_checkable
class SchedulerProtocol(Protocol):
    """
    Protocol for APScheduler.
    Minimal contract for job scheduling.
    """
    
    def add_job(
        self, 
        func: Callable, 
        trigger: Any = None, 
        **kwargs
    ) -> Any:
        """Add a job to scheduler."""
        ...
    
    def remove_job(self, job_id: str) -> None:
        """Remove job from scheduler."""
        ...
    
    def get_jobs(self) -> List[Any]:
        """Get all scheduled jobs."""
        ...


@runtime_checkable
class NotificationServiceProtocol(Protocol):
    """
    Protocol for NotificationService.
    Contract for reminder operations.
    """
    
    async def schedule(self, message: str, time: str) -> str:
        """Schedule reminder."""
        ...
    
    def list_scheduled(self) -> List[Dict[str, Any]]:
        """Get scheduled reminder list."""
        ...
    
    def cancel(self, job_id: str) -> bool:
        """Cancel reminder."""
        ...
