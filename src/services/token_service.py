"""
Token counting service for LLM context management.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Optional

from src.utils.logger import logger

try:
    import tiktoken
    TIKTOKEN_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    TIKTOKEN_AVAILABLE = False
    logger.info("tiktoken не установлен, используется приблизительный подсчёт токенов")


@lru_cache(maxsize=1)
def _get_tiktoken_encoder():
    """Возвращает кэшированный tiktoken encoder."""
    if TIKTOKEN_AVAILABLE:
        return tiktoken.get_encoding("cl100k_base")
    return None


class TokenService:
    """Сервис для подсчёта токенов в тексте."""

    def __init__(self) -> None:
        self._encoder: Optional[object] = _get_tiktoken_encoder()

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        if self._encoder:
            return len(self._encoder.encode(text))
        return len(text) // 3
