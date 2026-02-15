"""
Centralized logging configuration using loguru.
Supports JSON format for production and readable format for development.
"""

import sys
import os
from loguru import logger

# Remove default handler
logger.remove()

# Determine runtime mode
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FORMAT = os.getenv("LOG_FORMAT", "pretty")  # "json" or "pretty"

if LOG_FORMAT == "json":
    # JSON format for production (parsing, aggregation)
    logger.add(
        sys.stderr,
        level=LOG_LEVEL,
        format="{message}",
        serialize=True,  # JSON output
    )
else:
    # Readable format for development
    logger.add(
        sys.stderr,
        level=LOG_LEVEL,
        format="<level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        colorize=True,
    )

# Optional: file sink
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


__all__ = ["logger", "get_logger"]
