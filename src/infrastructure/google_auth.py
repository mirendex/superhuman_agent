"""
Централизованный сервис авторизации Google OAuth2.

Этот модуль устраняет дублирование логики авторизации между
GoogleCalendarManager, GoogleFitManager и GoogleTasksManager.

Поддерживает headless-авторизацию для серверов без GUI:
1. Генерирует URL для авторизации
2. Пользователь переходит по ссылке и получает код
3. Код обменивается на токен
"""

import os
from typing import Optional, List, Tuple
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow, Flow
from loguru import logger


class GoogleAuthService:
    """
    Singleton-сервис для управления Google OAuth2 credentials.
    
    Особенности:
    - Кеширует credentials после первой авторизации
    - Автоматически обновляет истекшие токены
    - Поддерживает CI/CD режим (без credentials файлов)
    - Поддерживает headless-авторизацию для серверов без GUI
    """
    
    _creds: Optional[Credentials] = None
    _pending_flow: Optional[Flow] = None  # Для headless OAuth
    _credentials_file: str = "credentials.json"
    _token_file: str = "token.json"
    
    # Redirect URI для headless (out-of-band) авторизации
    HEADLESS_REDIRECT_URI: str = "urn:ietf:wg:oauth:2.0:oob"
    
    # Единый набор scopes для всех сервисов
    DEFAULT_SCOPES: List[str] = [
        'https://www.googleapis.com/auth/calendar',
        'https://www.googleapis.com/auth/calendar.events',
        'https://www.googleapis.com/auth/fitness.activity.read',
        'https://www.googleapis.com/auth/fitness.sleep.read',
        'https://www.googleapis.com/auth/fitness.nutrition.read',
        'https://www.googleapis.com/auth/fitness.nutrition.write',
        'https://www.googleapis.com/auth/fitness.heart_rate.read',
        'https://www.googleapis.com/auth/fitness.body.read',
        'https://www.googleapis.com/auth/tasks',
        'https://www.googleapis.com/auth/tasks.readonly'
    ]
    
    # Максимальное количество попыток обновления токена
    MAX_AUTH_RETRIES: int = 2
    
    @classmethod
    def get_credentials(cls, scopes: Optional[List[str]] = None) -> Optional[Credentials]:
        """
        Получает и возвращает валидные Google credentials.
        
        Args:
            scopes: Список OAuth scopes. Если None, используются DEFAULT_SCOPES.
        
        Returns:
            Credentials объект или None (для CI/тестов без токенов).
        
        Note:
            Credentials кешируются после первого вызова. При изменении scopes
            используйте invalidate_credentials() для повторной авторизации.
        """
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
        
        # Возвращаем закешированные credentials если они валидны
        if cls._creds and cls._creds.valid:
            return cls._creds
        
        # Пытаемся получить новые credentials
        cls._creds = cls._authenticate(scopes, _retry_count=0)
        return cls._creds
    
    @classmethod
    def invalidate_credentials(cls) -> None:
        """
        Сбрасывает кеш credentials.
        
        Используйте если нужно принудительно обновить токен
        или изменить scopes.
        """
        cls._creds = None
        logger.info("🔄 Google credentials cache invalidated")

    @classmethod
    def reset_auth(cls) -> None:
        """Полностью сбрасывает авторизацию и удаляет локальный токен."""
        cls._creds = None
        cls._pending_flow = None
        cls._remove_token_file()
        logger.info("🧹 Google auth reset (token removed)")
    
    @classmethod
    def _authenticate(cls, scopes: List[str], _retry_count: int = 0) -> Optional[Credentials]:
        """
        Внутренний метод авторизации через OAuth2.
        
        Args:
            scopes: Список необходимых OAuth scopes.
            _retry_count: Счётчик попыток (для защиты от бесконечной рекурсии).
        
        Returns:
            Credentials объект или None.
        """
        # Защита от бесконечной рекурсии
        if _retry_count >= cls.MAX_AUTH_RETRIES:
            logger.error(
                "Превышено максимальное количество попыток авторизации Google",
                max_retries=cls.MAX_AUTH_RETRIES
            )
            return None
        
        # CI/CD режим: нет файлов авторизации
        if not os.path.exists(cls._credentials_file) and not os.path.exists(cls._token_file):
            logger.warning("⚠️ Google credentials not found. Using MOCK service (CI/Test Mode).")
            return None
        
        creds = None
        
        # Пытаемся загрузить существующий токен
        if os.path.exists(cls._token_file):
            try:
                creds = Credentials.from_authorized_user_file(cls._token_file, scopes)
            except Exception as e:
                logger.warning(f"⚠️ Failed to load token.json: {e}")
                creds = None
        
        # Проверяем валидность и обновляем при необходимости
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                # Пытаемся обновить истекший токен
                try:
                    creds.refresh(Request())
                    logger.info("🔄 Google token refreshed successfully")
                except Exception as e:
                    logger.warning(f"⚠️ Token refresh failed: {e}. Re-authenticating...")
                    # Удаляем невалидный токен и запускаем новую авторизацию
                    cls._remove_token_file()
                    return cls._authenticate(scopes, _retry_count=_retry_count + 1)
            else:
                # В продакшене не запускаем браузер — просим загрузить token.json через Telegram
                if os.getenv("ENV") == "PRODUCTION":
                    logger.error("❌ Token not found or invalid. Please upload token.json via Telegram bot.")
                    return None
                
                # Локально можно оставить старую логику для удобства разработки
                creds = cls._run_oauth_flow(scopes)
            
            # Сохраняем обновленный/новый токен
            if creds:
                cls._save_token(creds)
        
        return creds
    
    @classmethod
    def _run_oauth_flow(cls, scopes: List[str]) -> Optional[Credentials]:
        """
        Запускает интерактивный OAuth2 flow.
        
        Args:
            scopes: Список необходимых OAuth scopes.
        
        Returns:
            Новые Credentials или None при ошибке.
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
        """Сохраняет токен в файл."""
        try:
            with open(cls._token_file, 'w') as token_file:
                token_file.write(creds.to_json())
            logger.debug(f"💾 Token saved to {cls._token_file}")
        except Exception as e:
            logger.error(f"❌ Failed to save token: {e}")
    
    @classmethod
    def _remove_token_file(cls) -> None:
        """Удаляет файл токена."""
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
        Проверяет, требуется ли авторизация.
        
        Returns:
            True если нужна авторизация, False если токен валиден.
        """
        if scopes is None:
            scopes = cls.DEFAULT_SCOPES
            
        # Если есть валидные credentials в кеше
        if cls._creds and cls._creds.valid:
            return False
            
        # Пробуем загрузить токен из файла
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
        Генерирует URL для авторизации (headless flow).
        
        Используется для серверов без GUI. Пользователь переходит по ссылке,
        авторизуется и получает код, который затем передает боту.
        
        Args:
            scopes: OAuth scopes. Если None, используются DEFAULT_SCOPES.
        
        Returns:
            URL для авторизации или None при ошибке.
        
        Example:
            url = GoogleAuthService.generate_auth_url()
            # Отправить url пользователю
            # Получить код от пользователя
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
                prompt='consent'  # Всегда запрашивать refresh_token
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
        Обменивает код авторизации на токен (headless flow).
        
        Args:
            auth_code: Код авторизации, полученный пользователем.
        
        Returns:
            True если обмен успешен, False при ошибке.
        
        Note:
            Перед вызовом должен быть вызван generate_auth_url().
        """
        if not cls._pending_flow:
            logger.error("❌ No pending OAuth flow. Call generate_auth_url() first.")
            return False
        
        try:
            # Очищаем код от возможных пробелов
            auth_code = auth_code.strip()
            
            cls._pending_flow.fetch_token(code=auth_code)
            cls._creds = cls._pending_flow.credentials
            
            # Сохраняем токен
            cls._save_token(cls._creds)
            
            # Очищаем pending flow
            cls._pending_flow = None
            
            logger.info("✅ OAuth code exchanged successfully. Token saved.")
            return True
            
        except Exception as e:
            logger.error(f"❌ Failed to exchange auth code: {e}")
            cls._pending_flow = None
            return False
    
    @classmethod
    def cancel_pending_auth(cls) -> None:
        """Отменяет ожидающий OAuth flow."""
        cls._pending_flow = None
        logger.debug("🚫 Pending OAuth flow cancelled")
    
    @classmethod
    def has_pending_auth(cls) -> bool:
        """Проверяет, есть ли ожидающий OAuth flow."""
        return cls._pending_flow is not None
