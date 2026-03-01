"""
Middleware for aiogram 3.x.

Centralized handling: authorization, logging, etc.
"""

import os
from typing import Callable, Dict, Any, Awaitable
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery
from loguru import logger


class AccessControlMiddleware(BaseMiddleware):
    """
    Middleware for bot access restriction.

    Allows only events from a user ID specified in ALLOWED_USER_ID.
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
        Validate user access before invoking handler.

        Returns:
            Handler result or None (if access denied)
        """
        user_id = None
        
        # Extract user_id based on event type
        if isinstance(event, Message):
            user_id = str(event.from_user.id) if event.from_user else None
        elif isinstance(event, CallbackQuery):
            user_id = str(event.from_user.id) if event.from_user else None
        
        # Access check
        if user_id != self.allowed_user_id:
            logger.debug(f"Access denied for user {user_id}")
            return None  # Silently ignore
        
        # Access granted -> pass control to handler
        return await handler(event, data)


class LoggingMiddleware(BaseMiddleware):
    """
    Middleware for incoming event logging.

    Logs event type and processing time.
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
        
        # Log message text / callback data for better observability
        extra = ""
        if isinstance(event, Message) and event.text:
            extra = f": {event.text[:80]!r}"
        elif isinstance(event, Message) and event.caption:
            extra = f" [photo/media] caption={event.caption[:60]!r}"
        elif isinstance(event, Message) and (event.photo or event.voice or event.audio):
            extra = f" [media: {type(event).__name__}]"
        elif isinstance(event, CallbackQuery):
            extra = f": data={event.data!r}"
        logger.info(f"📥 {event_type} from user {user_id}{extra}")
        
        start_time = time.perf_counter()
        result = await handler(event, data)
        process_time = time.perf_counter() - start_time
        
        logger.info(f"📤 {event_type} done in {process_time:.3f}s")
        
        return result
