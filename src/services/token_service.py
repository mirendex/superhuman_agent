"""
Token counting service for LLM context management.
"""

from __future__ import annotations

from functools import lru_cache

try:
    import tiktoken
except ImportError as exc:  # pragma: no cover - required dependency
    raise ImportError(
        "tiktoken не установлен. Установите зависимость для корректного подсчёта токенов."
    ) from exc


@lru_cache(maxsize=1)
def _get_tiktoken_encoder():
    """Возвращает кэшированный tiktoken encoder."""
    return tiktoken.get_encoding("cl100k_base")


class TokenService:
    """Сервис для подсчёта токенов в тексте."""

    def __init__(self) -> None:
        self._encoder = _get_tiktoken_encoder()

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        return len(self._encoder.encode(text))
