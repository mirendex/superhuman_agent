"""
Centralized Google OAuth2 authorization service.

This module removes duplicated auth logic across
GoogleCalendarManager, GoogleFitManager, and GoogleTasksManager.

Supports headless authorization for servers without GUI:
1. Generates authorization URL
2. User opens the link and receives a code
3. Code is exchanged for a token
"""

import os
from typing import Optional, List, Tuple
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow, Flow
from loguru import logger


class GoogleAuthService:
    """
    Singleton service for managing Google OAuth2 credentials.

    Features:
    - Caches credentials after first authorization
    - Automatically refreshes expired tokens
    - Supports CI/CD mode (without credentials files)
    - Supports headless auth for GUI-less servers
    """
    
    _creds: Optional[Credentials] = None
    _pending_flow: Optional[Flow] = None  # For headless OAuth
    _credentials_file: str = "credentials.json"
    _token_file: str = "token.json"
    
    # Redirect URI for headless (out-of-band) authorization
    HEADLESS_REDIRECT_URI: str = "urn:ietf:wg:oauth:2.0:oob"
    
    # Unified set of scopes for all services
    DEFAULT_SCOPES: List[str] = [
        'https://www.googleapis.com/auth/calendar',
        'https://www.googleapis.com/auth/calendar.events',
        'https://www.googleapis.com/auth/fitness.activity.read',
        'https://www.googleapis.com/auth/fitness.sleep.read',
        'https://www.googleapis.com/auth/fitness.nutrition.read',
        'https://www.googleapis.com/auth/fitness.nutrition.write',
        'https://www.googleapis.com/auth/fitness.heart_rate.read',
        'https://www.googleapis.com/auth/fitness.oxygen_saturation.read',
        'https://www.googleapis.com/auth/fitness.body.read',
        'https://www.googleapis.com/auth/tasks',
        'https://www.googleapis.com/auth/tasks.readonly'
    ]
    
    # Maximum number of token refresh retries
    MAX_AUTH_RETRIES: int = 2
    
    @classmethod
    def get_credentials(cls, scopes: Optional[List[str]] = None) -> Optional[Credentials]:
        """
        Get and return valid Google credentials.

        Args:
            scopes: List of OAuth scopes. If None, DEFAULT_SCOPES are used.

        Returns:
            Credentials object or None (for CI/tests without tokens).

        Note:
            Credentials are cached after first call. If scopes change,
            use invalidate_credentials() to force re-authorization.
        """
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
        
        # Return cached credentials if still valid
        if cls._creds and cls._creds.valid:
            return cls._creds
        
        # Try to obtain fresh credentials
        cls._creds = cls._authenticate(scopes, _retry_count=0)
        return cls._creds
    
    @classmethod
    def invalidate_credentials(cls) -> None:
        """
        Reset credential cache.

        Use when token must be forcibly refreshed
        or scopes need to be changed.
        """
        cls._creds = None
        logger.info("🔄 Google credentials cache invalidated")

    @classmethod
    def reset_auth(cls) -> None:
        """Fully reset authorization and remove local token file."""
        cls._creds = None
        cls._pending_flow = None
        cls._remove_token_file()
        logger.info("🧹 Google auth reset (token removed)")
    
    @classmethod
    def _authenticate(cls, scopes: List[str], _retry_count: int = 0) -> Optional[Credentials]:
        """
        Internal OAuth2 authorization method.

        Args:
            scopes: Required OAuth scopes list.
            _retry_count: Retry counter (protection against infinite recursion).

        Returns:
            Credentials object or None.
        """
        # Protection from infinite recursion
        if _retry_count >= cls.MAX_AUTH_RETRIES:
            logger.error(
                "Exceeded maximum number of Google authorization attempts",
                max_retries=cls.MAX_AUTH_RETRIES
            )
            return None
        
        # CI/CD mode: no local authorization files
        if not os.path.exists(cls._credentials_file) and not os.path.exists(cls._token_file):
            logger.warning("⚠️ Google credentials not found. Using MOCK service (CI/Test Mode).")
            return None
        
        creds = None
        
        # Try to load existing token
        if os.path.exists(cls._token_file):
            try:
                creds = Credentials.from_authorized_user_file(cls._token_file, scopes)
            except Exception as e:
                logger.warning(f"⚠️ Failed to load token.json: {e}")
                creds = None
        
        # Validate and refresh if needed
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                # Try to refresh expired token
                try:
                    creds.refresh(Request())
                    logger.info("🔄 Google token refreshed successfully")
                except Exception as e:
                    logger.warning(f"⚠️ Token refresh failed: {e}. Re-authenticating...")
                    # Remove invalid token and restart authorization
                    cls._remove_token_file()
                    return cls._authenticate(scopes, _retry_count=_retry_count + 1)
            else:
                # In production do not open browser; request token.json upload via Telegram
                if os.getenv("ENV") == "PRODUCTION":
                    logger.error("❌ Token not found or invalid. Please upload token.json via Telegram bot.")
                    return None
                
                # Locally, keep interactive flow for developer convenience
                creds = cls._run_oauth_flow(scopes)
            
            # Save refreshed/new token
            if creds:
                cls._save_token(creds)
        
        return creds
    
    @classmethod
    def _run_oauth_flow(cls, scopes: List[str]) -> Optional[Credentials]:
        """
        Run interactive OAuth2 flow.

        Args:
            scopes: Required OAuth scopes list.

        Returns:
            New Credentials or None on failure.
        """
        if not os.path.exists(cls._credentials_file):
            logger.error(f"❌ {cls._credentials_file} not found. Cannot authenticate.")
            return None
        
        try:
            flow = InstalledAppFlow.from_client_secrets_file(
                cls._credentials_file, 
                scopes
            )
            creds = flow.run_local_server(port=0)
            logger.info("✅ Google OAuth2 authentication successful")
            return creds
        except Exception as e:
            logger.error(f"❌ OAuth Flow Error: {e}")
            return None
    
    @classmethod
    def _save_token(cls, creds: Credentials) -> None:
        """Save token to file."""
        try:
            with open(cls._token_file, 'w') as token_file:
                token_file.write(creds.to_json())
            logger.debug(f"💾 Token saved to {cls._token_file}")
        except Exception as e:
            logger.error(f"❌ Failed to save token: {e}")
    
    @classmethod
    def _remove_token_file(cls) -> None:
        """Delete token file."""
        if os.path.exists(cls._token_file):
            try:
                os.remove(cls._token_file)
                logger.debug(f"🗑️ Removed invalid {cls._token_file}")
            except Exception as e:
                logger.warning(f"⚠️ Failed to remove {cls._token_file}: {e}")

    # ==================== HEADLESS OAUTH FLOW ====================
    
    @classmethod
    def needs_authorization(cls, scopes: Optional[List[str]] = None) -> bool:
        """
        Check whether authorization is required.

        Returns:
            True if authorization is needed, False if token is valid.
        """
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
            
        # If valid cached credentials exist
        if cls._creds and cls._creds.valid:
            return False
            
        # Try loading token from file
        if os.path.exists(cls._token_file):
            try:
                creds = Credentials.from_authorized_user_file(cls._token_file, scopes)
                if creds.valid:
                    cls._creds = creds
                    return False
                if creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                        cls._creds = creds
                        cls._save_token(creds)
                        return False
                    except Exception:
                        pass
            except Exception:
                pass
        
        return True
    
    @classmethod
    def generate_auth_url(cls, scopes: Optional[List[str]] = None) -> Optional[str]:
        """
        Generate an authorization URL (headless flow).

        Used on GUI-less servers. The user opens the link,
        authorizes access, and sends the code back to the bot.
        
        Args:
            scopes: OAuth scopes. If `None`, `DEFAULT_SCOPES` are used.
        
        Returns:
            Authorization URL or `None` on error.
        
        Example:
            url = GoogleAuthService.generate_auth_url()
            # Send URL to user
            # Receive code from user
            success = GoogleAuthService.exchange_auth_code(code)
        """
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
            
        if not os.path.exists(cls._credentials_file):
            logger.error(f"❌ {cls._credentials_file} not found. Cannot generate auth URL.")
            return None
        
        try:
            cls._pending_flow = Flow.from_client_secrets_file(
                cls._credentials_file,
                scopes=scopes,
                redirect_uri=cls.HEADLESS_REDIRECT_URI
            )
            
            auth_url, _ = cls._pending_flow.authorization_url(
                access_type='offline',
                include_granted_scopes='true',
                prompt='consent'  # Always request refresh_token
            )
            
            logger.info("🔗 Generated OAuth authorization URL")
            return auth_url
            
        except Exception as e:
            logger.error(f"❌ Failed to generate auth URL: {e}")
            cls._pending_flow = None
            return None
    
    @classmethod
    def exchange_auth_code(cls, auth_code: str) -> bool:
        """
        Exchange authorization code for token (headless flow).

        Args:
            auth_code: Authorization code received by user.

        Returns:
            True if exchange succeeded, otherwise False.

        Note:
            generate_auth_url() must be called before this.
        """
        if not cls._pending_flow:
            logger.error("❌ No pending OAuth flow. Call generate_auth_url() first.")
            return False
        
        try:
            # Trim possible surrounding spaces
            auth_code = auth_code.strip()
            
            cls._pending_flow.fetch_token(code=auth_code)
            cls._creds = cls._pending_flow.credentials
            
            # Save token
            cls._save_token(cls._creds)
            
            # Clear pending flow
            cls._pending_flow = None
            
            logger.info("✅ OAuth code exchanged successfully. Token saved.")
            return True
            
        except Exception as e:
            logger.error(f"❌ Failed to exchange auth code: {e}")
            cls._pending_flow = None
            return False
    
    @classmethod
    def cancel_pending_auth(cls) -> None:
        """Cancel pending OAuth flow."""
        cls._pending_flow = None
        logger.debug("🚫 Pending OAuth flow cancelled")
    
    @classmethod
    def has_pending_auth(cls) -> bool:
        """Check whether pending OAuth flow exists."""
        return cls._pending_flow is not None
