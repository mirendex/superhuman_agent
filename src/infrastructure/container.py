"""
Service Container для Dependency Injection.

Централизованное хранилище всех сервисов приложения.
Избавляет от глобальных переменных и lazy loading паттернов.

Использование:
    # В main.py
    container = ServiceContainer()
    container.register_bot(bot)
    container.register_scheduler(scheduler)
    container.register_memory(AgentMemory())
    
    # В инструментах или агентах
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
    from src.agents.core_agent import LifeOSAgent  # <--- Добавлено для CoreAgent
    from src.services.auth_service import AuthService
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
    )
    from src.services.token_service import TokenService


# Константа по умолчанию для модели LLM
DEFAULT_LLM_MODEL = "google/gemini-3-flash-preview"


class ServiceContainer:
    """
    Контейнер зависимостей (Dependency Injection Container).
    
    Содержит все ключевые сервисы приложения:
    - bot: Telegram Bot
    - scheduler: APScheduler
    - memory: AgentMemory (база фактов)
    - strategist: StrategistAgent
    - health_coach: HealthCoachAgent
    - notification_service: NotificationService
    - core_agent: LifeOSAgent  # <--- Добавлено
    - auth_service: AuthService
    - user_id: ID разрешенного пользователя
    - user_tz: Таймзона пользователя
    - llm_model: Название модели LLM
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
        self._token_service: Optional["TokenService"] = None
        self._strategist: Optional["StrategistAgent"] = None
        self._health_coach: Optional["HealthCoachAgent"] = None
        self._notification_service: Optional["NotificationService"] = None
        self._core_agent: Optional["LifeOSAgent"] = None  # <--- Добавлено поле для агента
        self._auth_service: Optional["AuthService"] = None
        self._user_id: Optional[str] = None
        self._user_tz: str = "Europe/Berlin"
        self._llm_model: str = os.getenv("LLM_MODEL_NAME", DEFAULT_LLM_MODEL)
    
    # --- Регистрация сервисов ---
    
    def register_bot(self, bot: "Bot") -> "ServiceContainer":
        """Регистрирует Telegram Bot."""
        self._bot = bot
        return self
    
    def register_scheduler(self, scheduler: "AsyncIOScheduler") -> "ServiceContainer":
        """Регистрирует APScheduler."""
        self._scheduler = scheduler
        return self
    
    def register_memory(self, memory: "AgentMemory") -> "ServiceContainer":
        """Регистрирует AgentMemory."""
        self._memory = memory

        # Backward-compatible автопривязка критичного репозитория:
        # в некоторых сценариях register_repositories() может не вызываться явно.
        # Тогда checkins_repo должен быть доступен сразу после register_memory().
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
        token_service: Optional["TokenService"] = None,
    ) -> "ServiceContainer":
        """Регистрирует репозитории и связанные сервисы."""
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
        if token_service is not None:
            self._token_service = token_service
        return self
    
    def register_strategist(self, strategist: "StrategistAgent") -> "ServiceContainer":
        """Регистрирует StrategistAgent."""
        self._strategist = strategist
        return self
    
    def register_health_coach(self, health_coach: "HealthCoachAgent") -> "ServiceContainer":
        """Регистрирует HealthCoachAgent."""
        self._health_coach = health_coach
        return self
    
    def register_notification_service(self, service: "NotificationService") -> "ServiceContainer":
        """Регистрирует NotificationService."""
        self._notification_service = service
        return self
    
    def register_core_agent(self, agent: "LifeOSAgent") -> "ServiceContainer":
        """Регистрирует основной LifeOSAgent."""
        self._core_agent = agent
        return self

    def register_auth_service(self, service: "AuthService") -> "ServiceContainer":
        """Регистрирует AuthService."""
        self._auth_service = service
        return self
    
    def register_user(self, user_id: str, user_tz: str = "Europe/Berlin") -> "ServiceContainer":
        """Регистрирует данные пользователя."""
        self._user_id = user_id
        self._user_tz = user_tz
        return self
    
    # --- Получение сервисов (с проверкой) ---
    
    @property
    def llm_model(self) -> str:
        """Возвращает название модели LLM."""
        return self._llm_model
    
    @property
    def bot(self) -> "Bot":
        """Возвращает Bot. Бросает ошибку если не зарегистрирован."""
        if self._bot is None:
            raise RuntimeError("Bot not registered. Call container.register_bot() first.")
        return self._bot
    
    @property
    def scheduler(self) -> "AsyncIOScheduler":
        """Возвращает Scheduler. Бросает ошибку если не зарегистрирован."""
        if self._scheduler is None:
            raise RuntimeError("Scheduler not registered. Call container.register_scheduler() first.")
        return self._scheduler
    
    @property
    def memory(self) -> "AgentMemory":
        """Возвращает Memory. Бросает ошибку если не зарегистрирован."""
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
    def token_service(self) -> "TokenService":
        if self._token_service is None:
            raise RuntimeError("TokenService not registered.")
        return self._token_service
    
    @property
    def strategist(self) -> "StrategistAgent":
        """Возвращает Strategist. Бросает ошибку если не зарегистрирован."""
        if self._strategist is None:
            raise RuntimeError("Strategist not registered. Call container.register_strategist() first.")
        return self._strategist
    
    @property
    def health_coach(self) -> "HealthCoachAgent":
        """Возвращает HealthCoach. Бросает ошибку если не зарегистрирован."""
        if self._health_coach is None:
            raise RuntimeError("HealthCoach not registered. Call container.register_health_coach() first.")
        return self._health_coach
    
    @property
    def notification_service(self) -> "NotificationService":
        """Возвращает NotificationService. Бросает ошибку если не зарегистрирован."""
        if self._notification_service is None:
            raise RuntimeError("NotificationService not registered. Call container.register_notification_service() first.")
        return self._notification_service
    
    @property
    def core_agent(self) -> "LifeOSAgent":
        """Возвращает CoreAgent. Бросает ошибку если не зарегистрирован."""
        if self._core_agent is None:
            raise RuntimeError("CoreAgent not registered. Call container.register_core_agent() first.")
        return self._core_agent

    @property
    def auth_service(self) -> "AuthService":
        """Возвращает AuthService. Бросает ошибку если не зарегистрирован."""
        if self._auth_service is None:
            raise RuntimeError("AuthService not registered. Call container.register_auth_service() first.")
        return self._auth_service

    @auth_service.setter
    def auth_service(self, service: "AuthService") -> None:
        self._auth_service = service
    
    @property
    def user_id(self) -> str:
        """Возвращает User ID. Бросает ошибку если не зарегистрирован."""
        if self._user_id is None:
            raise RuntimeError("User not registered. Call container.register_user() first.")
        return self._user_id

    @user_id.setter
    def user_id(self, user_id: str) -> None:
        self._user_id = user_id
    
    @property
    def user_tz(self) -> str:
        """Возвращает таймзону пользователя."""
        return self._user_tz
    
    # --- Опциональные геттеры (для проверки наличия) ---
    
    def has_bot(self) -> bool:
        return self._bot is not None
    
    def has_scheduler(self) -> bool:
        return self._scheduler is not None
    
    def has_memory(self) -> bool:
        return self._memory is not None

    async def ensure_db_initialized(self) -> None:
        """Инициализирует БД при необходимости."""
        if self._memory is None:
            raise RuntimeError("Memory not registered. Call container.register_memory() first.")
        await self._memory.ensure_initialized()
    
    def has_strategist(self) -> bool:
        return self._strategist is not None
    
    def has_notification_service(self) -> bool:
        return self._notification_service is not None

    def has_auth_service(self) -> bool:
        return self._auth_service is not None


# --- Глобальный экземпляр контейнера (Singleton) ---
_container: Optional[ServiceContainer] = None


def init_container() -> ServiceContainer:
    """
    Инициализирует глобальный контейнер.
    Вызывается один раз при старте приложения.
    """
    global _container
    if _container is None:
        _container = ServiceContainer()
    return _container


def get_container() -> ServiceContainer:
    """
    Возвращает глобальный контейнер сервисов.
    Бросает ошибку если контейнер не был инициализирован.
    """
    if _container is None:
        raise RuntimeError(
            "ServiceContainer not initialized. Call init_container() in main.py first."
        )
    return _container


def set_container(container: ServiceContainer) -> None:
    """
    Устанавливает глобальный контейнер.
    Полезно для тестирования (можно внедрить mock-контейнер).
    """
    global _container
    _container = container
