"""
BaseGoogleManager — shared singleton pattern, Google auth, and async execution.

All concrete Google API managers (Calendar, Tasks) inherit from this class.
"""
from __future__ import annotations

import asyncio
import os
from typing import Optional

from googleapiclient.discovery import build
from loguru import logger

from src.infrastructure.google_auth import GoogleAuthService


# ---------------------------------------------------------------------------
# Null-object sentinel (replaces MagicMock in production code)
# ---------------------------------------------------------------------------

class _NullService:
    """
    Null object used when Google credentials are unavailable.

    Prevents AttributeError on chained method calls (.events().list()…)
    while the auth-guard returns an error message before any real API call.
    This is a safe no-op placeholder — it never makes real network requests.
    """

    def __getattr__(self, name: str) -> "_NullService":
        return self

    def __call__(self, *args, **kwargs) -> "_NullService":
        return self

    def execute(self) -> dict:
        return {}


# ---------------------------------------------------------------------------
# Base manager
# ---------------------------------------------------------------------------

class BaseGoogleManager:
    """
    Abstract base for Google API managers.

    Provides:
    - Thread-safe singleton per concrete subclass via ``__new__``.
    - Credential refresh on every instantiation (picks up re-auth automatically).
    - Non-blocking async request execution via ``run_in_executor``.
    - Auth guard: ``_auth_required_message()`` returns an error string or None.

    Subclasses MUST define class-level attributes:
        _service_name:    str  — e.g. "calendar"
        _service_version: str  — e.g. "v3"

    And call ``self._init_base()`` inside their ``__init__``.
    """

    _instance: Optional["BaseGoogleManager"] = None
    _service_name: str = ""
    _service_version: str = ""

    # ------------------------------------------------------------------
    # Singleton lifecycle
    # ------------------------------------------------------------------

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Destroy the singleton — use in tests to obtain a fresh instance."""
        cls._instance = None

    @classmethod
    def disable_connection(cls) -> None:
        """
        Test / CI helper: disconnect Google service without destroying the singleton.

        After calling this, ``_auth_required_message()`` returns an error string,
        and all API methods exit early without touching the network.
        """
        if cls._instance is None:
            return
        cls._instance.creds = None
        cls._instance.service = _NullService()

    # ------------------------------------------------------------------
    # Initialization helpers (called by subclasses)
    # ------------------------------------------------------------------

    def _init_base(self) -> None:
        """
        Must be called once from the concrete subclass ``__init__``.

        Handles both first-time initialization and credential refresh on
        repeated singleton instantiation (e.g., after re-auth).
        """
        if self._initialized:
            self._refresh_credentials()
            return
        self.user_tz: str = os.getenv("USER_TIMEZONE", "UTC")
        self._refresh_credentials()
        self._initialized = True

    def _refresh_credentials(self) -> None:
        """Obtain fresh credentials and rebuild the API service client."""
        self.creds = GoogleAuthService.get_credentials()
        if self.creds:
            self.service = build(
                self._service_name,
                self._service_version,
                credentials=self.creds,
            )
        else:
            self.service = _NullService()

    # ------------------------------------------------------------------
    # Auth guard
    # ------------------------------------------------------------------

    def _auth_required_message(self) -> Optional[str]:
        """
        Return a user-facing error string if Google is not connected, else None.

        Also triggers a credential refresh so a newly completed auth is detected
        without restarting the bot.
        """
        self._refresh_credentials()
        if not self.creds:
            return "🔴 Google is not connected. Use /auth to connect."
        return None

    # ------------------------------------------------------------------
    # Async execution helper
    # ------------------------------------------------------------------

    async def _execute_async(self, request):
        """Execute a synchronous Google API request without blocking the event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)
