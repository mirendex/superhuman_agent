"""
Utility for obtaining structured responses from LLM.

Uses instructor library to guarantee valid JSON
according to Pydantic schemas.
"""

import os
from typing import TypeVar, Type, List, Dict, Any, Optional
from pydantic import BaseModel
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
import instructor
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

T = TypeVar('T', bound=BaseModel)


class StructuredLLMClient:
    """
    Client for structured LLM responses.

    Uses instructor for:
    - Automatic Pydantic validation
    - Retry on invalid outputs
    - Multi-provider support (OpenAI, OpenRouter)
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
            api_key: API key (default from OPENROUTER_API_KEY)
            base_url: API URL (default OpenRouter)
            model: Default model (from LLM_MODEL_NAME or google/gemini-3-flash-preview)
            default_headers: Additional headers
        """
        self.model = model or os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        
        resolved_api_key = (
            api_key
            or os.getenv("OPENROUTER_API_KEY")
            or os.getenv("OPENAI_API_KEY")
        )

        if not resolved_api_key:
            if os.getenv("PYTEST_CURRENT_TEST") or os.getenv("TESTING") == "1":
                resolved_api_key = "DUMMY_TEST_KEY"
                logger.warning("LLM API key is missing; using dummy key for tests.")
            else:
                raise ValueError(
                    "Missing LLM API key. Set OPENROUTER_API_KEY or OPENAI_API_KEY, "
                    "or pass api_key explicitly."
                )

        # Create base AsyncOpenAI client
        base_client = AsyncOpenAI(
            api_key=resolved_api_key,
            base_url=base_url or "https://openrouter.ai/api/v1",
            default_headers=default_headers or {
                "HTTP-Referer": "https://github.com/LifeOS",
                "X-Title": "LifeOS"
            }
        )
        self.base_client = base_client
        
        # Wrap with instructor for structured outputs
        # mode=instructor.Mode.JSON enforces JSON responses
        self.client = instructor.from_openai(base_client, mode=instructor.Mode.JSON)
    
    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _create_with_retry(
        self,
        response_model: Type[T],
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        max_retries: int = 2,
        temperature: float = 0.7
    ) -> Optional[T]:
        """
        Create structured response according to a Pydantic model.

        Args:
            response_model: Pydantic class used for response validation
            messages: List of messages (system, user, assistant)
            model: Model (optional, defaults to constructor model)
            max_retries: Retry count for validation failures
            temperature: Generation temperature

        Returns:
            Validated response_model instance or None on error
        
        Example:
            >>> class UserIntent(BaseModel):
            ...     action: Literal["APPROVE", "REVISE"]
            ...     summary: str
            >>> 
            >>> intent = await client.create(
            ...     response_model=UserIntent,
            ...     messages=[{"role": "user", "content": "Yes, I approve"}]
            ... )
            >>> print(intent.action)  # "APPROVE"
        """
        result = await self.client.chat.completions.create(
            model=model or self.model,
            response_model=response_model,
            messages=messages,
            max_retries=max_retries,
            temperature=temperature
        )
        return result

    async def create(
        self,
        response_model: Type[T],
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        max_retries: int = 2,
        temperature: float = 0.7
    ) -> Optional[T]:
        """
        Create structured response according to Pydantic model.
        Returns None on error.
        """
        try:
            return await self._create_with_retry(
                response_model=response_model,
                messages=messages,
                model=model,
                max_retries=max_retries,
                temperature=temperature,
            )
        except Exception as e:
            logger.error(f"Structured LLM Error: {e}")
            return None
    
    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _create_text_with_retry(
        self,
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None
    ) -> str:
        """
        Get plain text response (without structuring).

        Args:
            messages: Message list
            model: Model (optional)
            temperature: Generation temperature

        Returns:
            Response text or error message
        """
        resp = await self.base_client.chat.completions.create(
            model=model or self.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens
        )
        return resp.choices[0].message.content

    async def create_text(
        self,
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None
    ) -> str:
        """
        Get plain text response (without structuring).
        Returns text or error message.
        """
        try:
            return await self._create_text_with_retry(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as e:
            logger.error(f"LLM Text Error: {e}")
            return "⚠️ API error."

    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def create_chat(self, **kwargs) -> Any:
        """
        Universal wrapper for raw chat.completions.create
        (supports tools, response_format, max_tokens, etc.).
        """
        return await self.base_client.chat.completions.create(**kwargs)


# Singleton instance for convenient use
_default_client: Optional[StructuredLLMClient] = None


def get_structured_client() -> StructuredLLMClient:
    """
    Return singleton StructuredLLMClient instance.

    Returns:
        Configured client for structured outputs
    """
    global _default_client
    if _default_client is None:
        _default_client = StructuredLLMClient()
    return _default_client
