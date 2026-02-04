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
    
    @property
    def user_id(self) -> str:
        """Возвращает User ID. Бросает ошибку если не зарегистрирован."""
        if self._user_id is None:
            raise RuntimeError("User not registered. Call container.register_user() first.")
        return self._user_id
    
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
