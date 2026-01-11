"""
Middleware для aiogram 3.x.

Централизованная обработка: авторизация, логирование и т.д.
"""

import os
from typing import Callable, Dict, Any, Awaitable
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery
from loguru import logger


class AccessControlMiddleware(BaseMiddleware):
    """
    Middleware для ограничения доступа к боту.
    
    Пропускает только сообщения от пользователя с ID,
    указанным в переменной окружения ALLOWED_USER_ID.
    """
    
    def __init__(self):
        self.allowed_user_id = os.getenv("ALLOWED_USER_ID")
        if not self.allowed_user_id:
            logger.warning("⚠️ ALLOWED_USER_ID not set! Bot will reject all users.")
    
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        """
        Проверяет доступ пользователя перед вызовом handler.
        
        Returns:
            Результат handler или None (если доступ запрещён)
        """
        user_id = None
        
        # Извлекаем user_id в зависимости от типа события
        if isinstance(event, Message):
            user_id = str(event.from_user.id) if event.from_user else None
        elif isinstance(event, CallbackQuery):
            user_id = str(event.from_user.id) if event.from_user else None
        
        # Проверка доступа
        if user_id != self.allowed_user_id:
            logger.debug(f"Access denied for user {user_id}")
            return None  # Молча игнорируем
        
        # Доступ разрешён — передаём управление handler'у
        return await handler(event, data)


class LoggingMiddleware(BaseMiddleware):
    """
    Middleware для логирования входящих событий.
    
    Логирует тип события и время обработки.
    """
    
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        import time
        
        event_type = type(event).__name__
        user_id = None
        
        if isinstance(event, (Message, CallbackQuery)):
            user_id = event.from_user.id if event.from_user else "unknown"
        
        logger.debug(f"📥 Incoming {event_type} from user {user_id}")
        
        start_time = time.perf_counter()
        result = await handler(event, data)
        process_time = time.perf_counter() - start_time
        
        logger.debug(f"📤 Processed {event_type} in {process_time:.3f}s")
        
        return result
