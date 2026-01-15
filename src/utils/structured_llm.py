"""
Утилита для получения структурированных ответов от LLM.

Использует библиотеку instructor для гарантированного
получения валидного JSON согласно Pydantic схемам.
"""

import os
from typing import TypeVar, Type, List, Dict, Any, Optional
from pydantic import BaseModel
from openai import AsyncOpenAI
import instructor
from loguru import logger

T = TypeVar('T', bound=BaseModel)


class StructuredLLMClient:
    """
    Клиент для получения структурированных ответов от LLM.
    
    Использует instructor для:
    - Автоматической валидации по Pydantic схемам
    - Retry при невалидных ответах
    - Поддержки различных провайдеров (OpenAI, OpenRouter)
    """
    
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        default_headers: Optional[Dict[str, str]] = None
    ):
        """
        Args:
            api_key: API ключ (по умолчанию из OPENROUTER_API_KEY)
            base_url: URL API (по умолчанию OpenRouter)
            model: Модель по умолчанию (из LLM_MODEL_NAME или google/gemini-3-flash-preview)
            default_headers: Дополнительные заголовки
        """
        self.model = model or os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        
        # Создаём базовый AsyncOpenAI клиент
        base_client = AsyncOpenAI(
            api_key=api_key or os.getenv("OPENROUTER_API_KEY"),
            base_url=base_url or "https://openrouter.ai/api/v1",
            default_headers=default_headers or {
                "HTTP-Referer": "https://github.com/LifeOS",
                "X-Title": "LifeOS"
            }
        )
        
        # Оборачиваем в instructor для structured outputs
        # mode=instructor.Mode.JSON гарантирует JSON ответ
        self.client = instructor.from_openai(base_client, mode=instructor.Mode.JSON)
    
    async def create(
        self,
        response_model: Type[T],
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        max_retries: int = 2,
        temperature: float = 0.7
    ) -> Optional[T]:
        """
        Создаёт структурированный ответ согласно Pydantic модели.
        
        Args:
            response_model: Pydantic класс для валидации ответа
            messages: Список сообщений (system, user, assistant)
            model: Модель (опционально, по умолчанию из конструктора)
            max_retries: Кол-во попыток при ошибке валидации
            temperature: Температура генерации
        
        Returns:
            Валидированный объект response_model или None при ошибке
        
        Example:
            >>> class UserIntent(BaseModel):
            ...     action: Literal["APPROVE", "REVISE"]
            ...     summary: str
            >>> 
            >>> intent = await client.create(
            ...     response_model=UserIntent,
            ...     messages=[{"role": "user", "content": "Да, утверждаю"}]
            ... )
            >>> print(intent.action)  # "APPROVE"
        """
        try:
            result = await self.client.chat.completions.create(
                model=model or self.model,
                response_model=response_model,
                messages=messages,
                max_retries=max_retries,
                temperature=temperature
            )
            return result
        except Exception as e:
            logger.error(f"Structured LLM Error: {e}")
            return None
    
    async def create_text(
        self,
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        temperature: float = 0.7
    ) -> str:
        """
        Получает обычный текстовый ответ (без структурирования).
        
        Args:
            messages: Список сообщений
            model: Модель (опционально)
            temperature: Температура генерации
        
        Returns:
            Текст ответа или сообщение об ошибке
        """
        try:
            # Используем базовый клиент напрямую для текстовых ответов
            base_client = AsyncOpenAI(
                api_key=os.getenv("OPENROUTER_API_KEY"),
                base_url="https://openrouter.ai/api/v1",
                default_headers={
                    "HTTP-Referer": "https://github.com/LifeOS",
                    "X-Title": "LifeOS"
                }
            )
            resp = await base_client.chat.completions.create(
                model=model or self.model,
                messages=messages,
                temperature=temperature
            )
            return resp.choices[0].message.content
        except Exception as e:
            logger.error(f"LLM Text Error: {e}")
            return "⚠️ Ошибка API."


# Singleton экземпляр для простого использования
_default_client: Optional[StructuredLLMClient] = None


def get_structured_client() -> StructuredLLMClient:
    """
    Возвращает singleton экземпляр StructuredLLMClient.
    
    Returns:
        Настроенный клиент для structured outputs
    """
    global _default_client
    if _default_client is None:
        _default_client = StructuredLLMClient()
    return _default_client
