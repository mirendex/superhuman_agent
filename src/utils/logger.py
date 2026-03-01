"""
Centralized logging configuration using loguru.
Supports JSON format for production and readable format for development.

All stdlib `logging` calls (aiogram, alembic, sqlalchemy, etc.) are intercepted
and forwarded to loguru via InterceptHandler so the level and format are unified.
"""

import sys
import os
import logging
from loguru import logger


class InterceptHandler(logging.Handler):
    """Route stdlib logging records into loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        # Map stdlib level name → loguru level (fallback to numeric)
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Walk up the call stack to find the real caller
        frame, depth = sys._getframe(6), 6
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def setup_logging() -> None:
    """
    Configure loguru and intercept all stdlib logging.

    Call this ONCE after load_dotenv() — ideally also after any library
    (e.g. alembic) that resets stdlib logging via fileConfig.
    """
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
    LOG_FORMAT = os.getenv("LOG_FORMAT", "pretty")  # "json" | "pretty"

    # --- Loguru sinks ---
    logger.remove()

    if LOG_FORMAT == "json":
        logger.add(
            sys.stderr,
            level=LOG_LEVEL,
            format="{message}",
            serialize=True,
        )
    else:
        logger.add(
            sys.stderr,
            level=LOG_LEVEL,
            format=(
                "<level>{level: <8}</level> | "
                "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
                "<level>{message}</level>"
            ),
            colorize=True,
        )

    # Optional file sink
    LOG_FILE = os.getenv("LOG_FILE")
    if LOG_FILE:
        logger.add(
            LOG_FILE,
            rotation="10 MB",
            retention="7 days",
            compression="gz",
            level=LOG_LEVEL,
            serialize=(LOG_FORMAT == "json"),
        )

    # --- Intercept all stdlib logging → loguru ---
    # force=True removes any handlers added by fileConfig (e.g. alembic)
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

    # Always silence extremely noisy low-level libs — their DEBUG is useless for app dev.
    # Set to WARNING regardless of LOG_LEVEL so our own DEBUG logs stay clean.
    _noisy = (
        "aiosqlite",        # per-operation SQL thread noise
        "sqlalchemy.engine",
        "sqlalchemy.pool",
        "httpx",
        "httpcore",
        "asyncio",
        "apscheduler",
        "apscheduler.executors",
        "apscheduler.executors.default",
        "apscheduler.schedulers",
        "apscheduler.schedulers.base",
        "googleapiclient",
        "google.auth",
        "urllib3",
        "charset_normalizer",
    )
    for name in _noisy:
        logging.getLogger(name).setLevel(logging.WARNING)


# Auto-configure on import (may be overridden by an explicit setup_logging() call later)
setup_logging()


def get_logger(name: str = None):
    """
    Return logger with optional bound context name.

    Args:
        name: Module/context name for logging

    Returns:
        Configured logger

    Example:
        from src.utils.logger import get_logger
        logger = get_logger(__name__)
        logger.info("Something happened", extra_data={"key": "value"})
    """
    if name:
        return logger.bind(name=name)
    return logger


__all__ = ["logger", "get_logger", "setup_logging"]
