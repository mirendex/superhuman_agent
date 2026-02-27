"""
Centralized Google OAuth2 authorization service.

Stores tokens in the database (GoogleIntegration table) instead of local files.
OAuth client credentials are read from environment variables.
"""

import asyncio
import json
import os
from typing import Optional, List

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from loguru import logger


def _get_client_config() -> Optional[dict]:
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    project_id = os.getenv("GOOGLE_PROJECT_ID", "lifeos")
    if not client_id or not client_secret:
        return None
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "project_id": project_id,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob", "http://localhost"],
        }
    }


def _run_async(coro):
    """Run an async coroutine from synchronous code, reusing the running loop if possible."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


class GoogleAuthService:
    _creds: Optional[Credentials] = None
    _pending_flow: Optional[Flow] = None
    _repo = None  # GoogleIntegrationRepository — set via configure()
    _user_id: str = "default"

    HEADLESS_REDIRECT_URI: str = "urn:ietf:wg:oauth:2.0:oob"

    DEFAULT_SCOPES: List[str] = [
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/fitness.activity.read",
        "https://www.googleapis.com/auth/fitness.sleep.read",
        "https://www.googleapis.com/auth/fitness.nutrition.read",
        "https://www.googleapis.com/auth/fitness.nutrition.write",
        "https://www.googleapis.com/auth/fitness.heart_rate.read",
        "https://www.googleapis.com/auth/fitness.oxygen_saturation.read",
        "https://www.googleapis.com/auth/fitness.body.read",
        "https://www.googleapis.com/auth/tasks",
        "https://www.googleapis.com/auth/tasks.readonly",
    ]

    MAX_AUTH_RETRIES: int = 2

    @classmethod
    def configure(cls, repo, user_id: str = "default") -> None:
        """Inject the GoogleIntegrationRepository and user_id at startup."""
        cls._repo = repo
        cls._user_id = user_id

    # ==================== TOKEN PERSISTENCE (DB) ====================

    @classmethod
    def _load_token_from_db(cls) -> Optional[str]:
        if cls._repo is None:
            return None
        return _run_async(cls._repo.get_token(cls._user_id))

    @classmethod
    def _save_token_to_db(cls, creds: Credentials) -> None:
        if cls._repo is None:
            logger.warning("GoogleAuthService: no repo configured, token NOT saved")
            return
        _run_async(cls._repo.save_token(cls._user_id, creds.to_json()))
        logger.debug("💾 Token saved to database")

    @classmethod
    def _delete_token_from_db(cls) -> None:
        if cls._repo is None:
            return
        _run_async(cls._repo.delete_token(cls._user_id))

    # ==================== PUBLIC API ====================

    @classmethod
    def get_credentials(cls, scopes: Optional[List[str]] = None) -> Optional[Credentials]:
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
        if cls._creds and cls._creds.valid:
            return cls._creds
        cls._creds = cls._authenticate(scopes, _retry_count=0)
        return cls._creds

    @classmethod
    def invalidate_credentials(cls) -> None:
        cls._creds = None
        logger.info("🔄 Google credentials cache invalidated")

    @classmethod
    def reset_auth(cls) -> None:
        cls._creds = None
        cls._pending_flow = None
        cls._delete_token_from_db()
        logger.info("🧹 Google auth reset (token removed from DB)")

    # ==================== CORE AUTH LOGIC ====================

    @classmethod
    def _authenticate(cls, scopes: List[str], _retry_count: int = 0) -> Optional[Credentials]:
        if _retry_count >= cls.MAX_AUTH_RETRIES:
            logger.error("Exceeded maximum Google authorization attempts")
            return None

        client_config = _get_client_config()
        token_json_str = cls._load_token_from_db()

        if not client_config and not token_json_str:
            logger.warning("⚠️ Google credentials not configured. CI/Test mode.")
            return None

        creds = None

        if token_json_str:
            try:
                token_data = json.loads(token_json_str)
                creds = Credentials.from_authorized_user_info(token_data, scopes)
            except Exception as e:
                logger.warning(f"⚠️ Failed to load token from DB: {e}")
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                    logger.info("🔄 Google token refreshed successfully")
                except Exception as e:
                    logger.warning(f"⚠️ Token refresh failed: {e}. Re-authenticating...")
                    cls._delete_token_from_db()
                    return cls._authenticate(scopes, _retry_count=_retry_count + 1)
            else:
                logger.error("❌ Token not found or invalid. Use /auth in Telegram.")
                return None

            if creds:
                cls._save_token_to_db(creds)

        return creds

    # ==================== HEADLESS OAUTH ====================

    @classmethod
    def needs_authorization(cls, scopes: Optional[List[str]] = None) -> bool:
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
        if cls._creds and cls._creds.valid:
            return False
        token_json_str = cls._load_token_from_db()
        if token_json_str:
            try:
                token_data = json.loads(token_json_str)
                creds = Credentials.from_authorized_user_info(token_data, scopes)
                if creds.valid:
                    cls._creds = creds
                    return False
                if creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                        cls._creds = creds
                        cls._save_token_to_db(creds)
                        return False
                    except Exception:
                        pass
            except Exception:
                pass
        return True

    @classmethod
    def generate_auth_url(cls, scopes: Optional[List[str]] = None) -> Optional[str]:
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
        client_config = _get_client_config()
        if not client_config:
            logger.error("❌ GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set.")
            return None
        try:
            cls._pending_flow = Flow.from_client_config(
                client_config,
                scopes=scopes,
                redirect_uri=cls.HEADLESS_REDIRECT_URI,
            )
            auth_url, _ = cls._pending_flow.authorization_url(
                access_type="offline",
                include_granted_scopes="true",
                prompt="consent",
            )
            logger.info("🔗 Generated OAuth authorization URL")
            return auth_url
        except Exception as e:
            logger.error(f"❌ Failed to generate auth URL: {e}")
            cls._pending_flow = None
            return None

    @classmethod
    def exchange_auth_code(cls, auth_code: str) -> bool:
        if not cls._pending_flow:
            logger.error("❌ No pending OAuth flow. Call generate_auth_url() first.")
            return False
        try:
            auth_code = auth_code.strip()
            cls._pending_flow.fetch_token(code=auth_code)
            cls._creds = cls._pending_flow.credentials
            cls._save_token_to_db(cls._creds)
            cls._pending_flow = None
            logger.info("✅ OAuth code exchanged. Token saved to DB.")
            return True
        except Exception as e:
            logger.error(f"❌ Failed to exchange auth code: {e}")
            cls._pending_flow = None
            return False

    @classmethod
    def cancel_pending_auth(cls) -> None:
        cls._pending_flow = None

    @classmethod
    def has_pending_auth(cls) -> bool:
        return cls._pending_flow is not None
