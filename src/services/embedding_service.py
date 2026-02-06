from __future__ import annotations

import os
from typing import Dict, List, Optional

from openai import AsyncOpenAI

from src.protocols import EmbeddingProtocol
from src.utils.logger import logger


class EmbeddingError(Exception):
    """Ошибка получения эмбеддинга."""


class OpenAIEmbeddingService(EmbeddingProtocol):
    def __init__(
        self,
        client: Optional[AsyncOpenAI] = None,
        *,
        model: str = "text-embedding-3-small",
        cache_max_size: int = 100,
    ) -> None:
        self._client = client or AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
        )
        self._model = model
        self._cache_max_size = cache_max_size
        self._cache: Dict[str, List[float]] = {}

    async def get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        if not text:
            return []

        cache_key = text[:200]
        if use_cache and cache_key in self._cache:
            return self._cache[cache_key]

        try:
            resp = await self._client.embeddings.create(
                input=text,
                model=self._model,
            )
            embedding = resp.data[0].embedding

            if use_cache:
                if len(self._cache) >= self._cache_max_size:
                    oldest_key = next(iter(self._cache))
                    del self._cache[oldest_key]
                self._cache[cache_key] = embedding

            return embedding
        except Exception as e:
            logger.warning("Ошибка получения эмбеддинга", error=str(e))
            raise EmbeddingError("Не удалось получить эмбеддинг") from e
