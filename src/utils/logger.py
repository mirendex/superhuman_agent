"""
Централизованная конфигурация логирования с использованием loguru.
Поддерживает JSON-формат для production и читаемый формат для development.
"""

import sys
import os
from loguru import logger

# Удаляем стандартный handler
logger.remove()

# Определяем режим работы
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FORMAT = os.getenv("LOG_FORMAT", "pretty")  # "json" или "pretty"

if LOG_FORMAT == "json":
    # JSON-формат для production (парсинг, агрегация логов)
    logger.add(
        sys.stderr,
        level=LOG_LEVEL,
        format="{message}",
        serialize=True,  # JSON output
    )
else:
    # Читаемый формат для development
    logger.add(
        sys.stderr,
        level=LOG_LEVEL,
        format="<level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        colorize=True,
    )

# Опционально: запись в файл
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
    Возвращает логгер с указанным именем контекста.
    
    Args:
        name: Имя модуля/контекста для логирования
        
    Returns:
        Сконфигурированный логгер
        
    Example:
        from src.utils.logger import get_logger
        logger = get_logger(__name__)
        logger.info("Something happened", extra_data={"key": "value"})
    """
    if name:
        return logger.bind(name=name)
    return logger


__all__ = ["logger", "get_logger"]
