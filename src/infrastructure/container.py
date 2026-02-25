"""
Service Container for Dependency Injection.

Centralized storage for all application services.
Eliminates global variables and ad-hoc lazy-loading patterns.

Usage:
    # In main.py
    container = ServiceContainer()
    container.register_bot(bot)
    container.register_scheduler(scheduler)
    container.register_memory(AgentMemory())

    # In tools or agents
    from src.infrastructure.container import get_container
    memory = get_container().memory
"""

from __future__ import annotations

import os
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from aiogram import Bot
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from src.database.memory import AgentMemory
    from src.agents.strategist import StrategistAgent
    from src.agents.health_coach import HealthCoachAgent
    from src.tools.notification_tools import NotificationService
    from src.agents.core_agent import LifeOSAgent  # Added for CoreAgent
    from src.services.auth_service import AuthService
    from src.services.voice_service import VoiceService
    from src.database.repositories import (
        MessagesRepository,
        FactsRepository,
        UserProfileRepository,
        NutritionRepository,
        SystemStateRepository,
        PendingActionsRepository,
        GoalsRepository,
        ReviewsRepository,
        CheckinsRepository,
        EnergyStateRepository,
    )
    from src.services.token_service import TokenService


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set.")
    return value



class ServiceContainer:
    """
    Dependency Injection container.

    Holds all key application services:
    - bot: Telegram Bot
    - scheduler: APScheduler
    - memory: AgentMemory (fact store)
    - strategist: StrategistAgent
    - health_coach: HealthCoachAgent
    - notification_service: NotificationService
    - core_agent: LifeOSAgent
    - auth_service: AuthService
    - user_id: allowed user ID
    - user_tz: user timezone
    - llm_model: LLM model name
    """
    
    def __init__(self):
        self._bot: Optional["Bot"] = None
        self._scheduler: Optional["AsyncIOScheduler"] = None
        self._memory: Optional["AgentMemory"] = None
        self._messages_repo: Optional["MessagesRepository"] = None
        self._profile_repo: Optional["UserProfileRepository"] = None
        self._nutrition_repo: Optional["NutritionRepository"] = None
        self._facts_repo: Optional["FactsRepository"] = None
        self._system_state_repo: Optional["SystemStateRepository"] = None
        self._pending_actions_repo: Optional["PendingActionsRepository"] = None
        self._goals_repo: Optional["GoalsRepository"] = None
        self._reviews_repo: Optional["ReviewsRepository"] = None
        self._checkins_repo: Optional["CheckinsRepository"] = None
        self._energy_state_repo: Optional["EnergyStateRepository"] = None
        self._token_service: Optional["TokenService"] = None
        self._strategist: Optional["StrategistAgent"] = None
        self._health_coach: Optional["HealthCoachAgent"] = None
        self._notification_service: Optional["NotificationService"] = None
        self._core_agent: Optional["LifeOSAgent"] = None  # Added field for core agent
        self._auth_service: Optional["AuthService"] = None
        self._voice_service: Optional["VoiceService"] = None
        self._user_id: Optional[str] = None
        self._user_tz: str = "Europe/Berlin"
        self._llm_model: str = _require_env("LLM_MODEL_NAME")
    
    # --- Service registration ---
    
    def register_bot(self, bot: "Bot") -> "ServiceContainer":
        """Register Telegram Bot."""
        self._bot = bot
        return self
    
    def register_scheduler(self, scheduler: "AsyncIOScheduler") -> "ServiceContainer":
        """Register APScheduler."""
        self._scheduler = scheduler
        return self
    
    def register_memory(self, memory: "AgentMemory") -> "ServiceContainer":
        """Register AgentMemory."""
        self._memory = memory

        # Backward-compatible auto-binding for critical repository:
        # in some scenarios register_repositories() may not be called explicitly.
        # Then checkins_repo must be available right after register_memory().
        checkins_repo = getattr(memory, "checkins_repo", None)
        if checkins_repo is not None and self._checkins_repo is None:
            self._checkins_repo = checkins_repo

        return self

    def register_repositories(
        self,
        *,
        messages_repo: Optional["MessagesRepository"] = None,
        profile_repo: Optional["UserProfileRepository"] = None,
        nutrition_repo: Optional["NutritionRepository"] = None,
        facts_repo: Optional["FactsRepository"] = None,
        system_state_repo: Optional["SystemStateRepository"] = None,
        pending_actions_repo: Optional["PendingActionsRepository"] = None,
        goals_repo: Optional["GoalsRepository"] = None,
        reviews_repo: Optional["ReviewsRepository"] = None,
        checkins_repo: Optional["CheckinsRepository"] = None,
        energy_state_repo: Optional["EnergyStateRepository"] = None,
        token_service: Optional["TokenService"] = None,
    ) -> "ServiceContainer":
        """Register repositories and related services."""
        if messages_repo is not None:
            self._messages_repo = messages_repo
        if profile_repo is not None:
            self._profile_repo = profile_repo
        if nutrition_repo is not None:
            self._nutrition_repo = nutrition_repo
        if facts_repo is not None:
            self._facts_repo = facts_repo
        if system_state_repo is not None:
            self._system_state_repo = system_state_repo
        if pending_actions_repo is not None:
            self._pending_actions_repo = pending_actions_repo
        if goals_repo is not None:
            self._goals_repo = goals_repo
        if reviews_repo is not None:
            self._reviews_repo = reviews_repo
        if checkins_repo is not None:
            self._checkins_repo = checkins_repo
        if energy_state_repo is not None:
            self._energy_state_repo = energy_state_repo
        if token_service is not None:
            self._token_service = token_service
        return self
    
    def register_strategist(self, strategist: "StrategistAgent") -> "ServiceContainer":
        """Register StrategistAgent."""
        self._strategist = strategist
        return self
    
    def register_health_coach(self, health_coach: "HealthCoachAgent") -> "ServiceContainer":
        """Register HealthCoachAgent."""
        self._health_coach = health_coach
        return self
    
    def register_notification_service(self, service: "NotificationService") -> "ServiceContainer":
        """Register NotificationService."""
        self._notification_service = service
        return self
    
    def register_core_agent(self, agent: "LifeOSAgent") -> "ServiceContainer":
        """Register primary LifeOSAgent."""
        self._core_agent = agent
        return self

    def register_auth_service(self, service: "AuthService") -> "ServiceContainer":
        """Register AuthService."""
        self._auth_service = service
        return self

    def register_voice_service(self, service: "VoiceService") -> "ServiceContainer":
        """Register VoiceService."""
        self._voice_service = service
        return self

    def register_user(self, user_id: str, user_tz: str = "Europe/Berlin") -> "ServiceContainer":
        """Register user data."""
        self._user_id = user_id
        self._user_tz = user_tz
        return self
    
    # --- Service accessors (with validation) ---
    
    @property
    def llm_model(self) -> str:
        """Return LLM model name."""
        return self._llm_model
    
    @property
    def bot(self) -> "Bot":
        """Return Bot. Raise error if not registered."""
        if self._bot is None:
            raise RuntimeError("Bot not registered. Call container.register_bot() first.")
        return self._bot
    
    @property
    def scheduler(self) -> "AsyncIOScheduler":
        """Return Scheduler. Raise error if not registered."""
        if self._scheduler is None:
            raise RuntimeError("Scheduler not registered. Call container.register_scheduler() first.")
        return self._scheduler
    
    @property
    def memory(self) -> "AgentMemory":
        """Return Memory. Raise error if not registered."""
        if self._memory is None:
            raise RuntimeError("Memory not registered. Call container.register_memory() first.")
        return self._memory

    @property
    def messages_repo(self) -> "MessagesRepository":
        if self._messages_repo is None:
            raise RuntimeError("MessagesRepository not registered.")
        return self._messages_repo

    @property
    def profile_repo(self) -> "UserProfileRepository":
        if self._profile_repo is None:
            raise RuntimeError("UserProfileRepository not registered.")
        return self._profile_repo

    @property
    def nutrition_repo(self) -> "NutritionRepository":
        if self._nutrition_repo is None:
            raise RuntimeError("NutritionRepository not registered.")
        return self._nutrition_repo

    @property
    def facts_repo(self) -> "FactsRepository":
        if self._facts_repo is None:
            raise RuntimeError("FactsRepository not registered.")
        return self._facts_repo

    @property
    def system_state_repo(self) -> "SystemStateRepository":
        if self._system_state_repo is None:
            raise RuntimeError("SystemStateRepository not registered.")
        return self._system_state_repo

    @property
    def pending_actions_repo(self) -> "PendingActionsRepository":
        if self._pending_actions_repo is None:
            raise RuntimeError("PendingActionsRepository not registered.")
        return self._pending_actions_repo

    @pending_actions_repo.setter
    def pending_actions_repo(self, repo: "PendingActionsRepository") -> None:
        self._pending_actions_repo = repo

    @property
    def goals_repo(self) -> "GoalsRepository":
        if self._goals_repo is None:
            raise RuntimeError("GoalsRepository not registered.")
        return self._goals_repo

    @property
    def reviews_repo(self) -> "ReviewsRepository":
        if self._reviews_repo is None:
            raise RuntimeError("ReviewsRepository not registered.")
        return self._reviews_repo

    @property
    def checkins_repo(self) -> "CheckinsRepository":
        if self._checkins_repo is None:
            raise RuntimeError("CheckinsRepository not registered.")
        return self._checkins_repo

    @property
    def energy_state_repo(self) -> "EnergyStateRepository":
        if self._energy_state_repo is None:
            raise RuntimeError("EnergyStateRepository not registered.")
        return self._energy_state_repo

    @property
    def token_service(self) -> "TokenService":
        if self._token_service is None:
            raise RuntimeError("TokenService not registered.")
        return self._token_service
    
    @property
    def strategist(self) -> "StrategistAgent":
        """Return Strategist. Raise error if not registered."""
        if self._strategist is None:
            raise RuntimeError("Strategist not registered. Call container.register_strategist() first.")
        return self._strategist
    
    @property
    def health_coach(self) -> "HealthCoachAgent":
        """Return HealthCoach. Raise error if not registered."""
        if self._health_coach is None:
            raise RuntimeError("HealthCoach not registered. Call container.register_health_coach() first.")
        return self._health_coach
    
    @property
    def notification_service(self) -> "NotificationService":
        """Return NotificationService. Raise error if not registered."""
        if self._notification_service is None:
            raise RuntimeError("NotificationService not registered. Call container.register_notification_service() first.")
        return self._notification_service
    
    @property
    def core_agent(self) -> "LifeOSAgent":
        """Return CoreAgent. Raise error if not registered."""
        if self._core_agent is None:
            raise RuntimeError("CoreAgent not registered. Call container.register_core_agent() first.")
        return self._core_agent

    @property
    def auth_service(self) -> "AuthService":
        """Return AuthService. Raise error if not registered."""
        if self._auth_service is None:
            raise RuntimeError("AuthService not registered. Call container.register_auth_service() first.")
        return self._auth_service

    @auth_service.setter
    def auth_service(self, service: "AuthService") -> None:
        self._auth_service = service

    @property
    def voice_service(self) -> "VoiceService":
        if self._voice_service is None:
            raise RuntimeError("VoiceService not registered. Call container.register_voice_service() first.")
        return self._voice_service

    @property
    def user_id(self) -> str:
        """Return user ID. Raise error if not registered."""
        if self._user_id is None:
            raise RuntimeError("User not registered. Call container.register_user() first.")
        return self._user_id

    @user_id.setter
    def user_id(self, user_id: str) -> None:
        self._user_id = user_id
    
    @property
    def user_tz(self) -> str:
        """Return user timezone."""
        return self._user_tz
    
    # --- Optional getters (presence checks) ---
    
    def has_bot(self) -> bool:
        return self._bot is not None
    
    def has_scheduler(self) -> bool:
        return self._scheduler is not None
    
    def has_memory(self) -> bool:
        return self._memory is not None

    async def ensure_db_initialized(self) -> None:
        """Initialize DB if needed."""
        if self._memory is None:
            raise RuntimeError("Memory not registered. Call container.register_memory() first.")
        await self._memory.ensure_initialized()
    
    def has_strategist(self) -> bool:
        return self._strategist is not None
    
    def has_notification_service(self) -> bool:
        return self._notification_service is not None

    def has_auth_service(self) -> bool:
        return self._auth_service is not None


# --- Global container instance (Singleton) ---
_container: Optional[ServiceContainer] = None


def init_container() -> ServiceContainer:
    """
    Initialize global container.
    Called once at application startup.
    """
    global _container
    if _container is None:
        _container = ServiceContainer()
    return _container


def get_container() -> ServiceContainer:
    """
    Return global service container.
    Raises error if container has not been initialized.
    """
    if _container is None:
        raise RuntimeError(
            "ServiceContainer not initialized. Call init_container() in main.py first."
        )
    return _container


def set_container(container: ServiceContainer) -> None:
    """
    Set global container.
    Useful for tests (allows injecting a mock container).
    """
    global _container
    _container = container
