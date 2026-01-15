"""
Централизованный сервис авторизации Google OAuth2.

Этот модуль устраняет дублирование логики авторизации между
GoogleCalendarManager, GoogleFitManager и GoogleTasksManager.
"""

import os
from typing import Optional, List
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger


class GoogleAuthService:
    """
    Singleton-сервис для управления Google OAuth2 credentials.
    
    Особенности:
    - Кеширует credentials после первой авторизации
    - Автоматически обновляет истекшие токены
    - Поддерживает CI/CD режим (без credentials файлов)
    """
    
    _creds: Optional[Credentials] = None
    _credentials_file: str = "credentials.json"
    _token_file: str = "token.json"
    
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
        cls._creds = cls._authenticate(scopes)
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
    def _authenticate(cls, scopes: List[str]) -> Optional[Credentials]:
        """
        Внутренний метод авторизации через OAuth2.
        
        Args:
            scopes: Список необходимых OAuth scopes.
        
        Returns:
            Credentials объект или None.
        """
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
                    return cls._authenticate(scopes)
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
