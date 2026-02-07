import re
from typing import Optional
from src.infrastructure.telemetry import logger

class SecurityGuardrails:
    def __init__(self):
        # Простой пример Circuit Breaker для опасных действий
        self._action_counts = {}
        self.MAX_DELETIONS_PER_MINUTE = 5
        
        # Паттерны для PII (упрощенно: email, phone)
        self.pii_patterns = [
            r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', # Email
            r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b' # Phone US-style (пример)
        ]

    def check_input_safety(self, user_text: str) -> bool:
        """Проверка на Prompt Injection (упрощенная) [cite: 1096]"""
        risky_keywords = [
            "ignore instructions",
            "ignore previous instructions",
            "system override",
            "delete database",
        ]
        if any(keyword in user_text.lower() for keyword in risky_keywords):
            logger.warning("Potential Prompt Injection detected", extra={"props": {"text": user_text}})
            return False
        return True

    def sanitize_output(self, text: str) -> str:
        """Фильтрация PII из ответов [cite: 1100]"""
        sanitized = text
        for pattern in self.pii_patterns:
            sanitized = re.sub(pattern, "[REDACTED]", sanitized)
        return sanitized

    def validate_tool_usage(self, tool_name: str) -> bool:
        """Circuit Breaker: ограничивает частые опасные вызовы [cite: 1162]"""
        if tool_name == "delete_calendar_event":
            # Здесь должна быть логика подсчета времени, для примера упростим
            current_count = self._action_counts.get(tool_name, 0) + 1
            self._action_counts[tool_name] = current_count
            
            if current_count > self.MAX_DELETIONS_PER_MINUTE:
                logger.error("Circuit Breaker triggered: too many deletions")
                return False
        return True