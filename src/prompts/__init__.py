"""
Модуль загрузки промптов из YAML файлов.
Поддерживает горячую перезагрузку для быстрой итерации.
"""

import os
import yaml
from pathlib import Path
from typing import Any, Optional
from functools import lru_cache
import time
from src.utils.logger import logger

# Директория с промптами
PROMPTS_DIR = Path(__file__).parent


class PromptManager:
    """
    Менеджер промптов с поддержкой горячей перезагрузки.
    
    Использование:
        prompts = PromptManager()
        system_prompt = prompts.get("core_agent.system_prompt")
        formatted = prompts.get("strategist.hierarchy_prompt", context="...", goal="...")
    """
    
    def __init__(self, auto_reload: bool = True, reload_interval: int = 30):
        """
        Args:
            auto_reload: Включить автоматическую перезагрузку при изменении файлов
            reload_interval: Минимальный интервал проверки изменений (секунды)
        """
        self._cache: dict[str, dict] = {}
        self._file_mtimes: dict[str, float] = {}
        self._last_check: float = 0
        self.auto_reload = auto_reload
        self.reload_interval = reload_interval
        self._load_all_prompts()
    
    def _load_all_prompts(self) -> None:
        """Загружает все YAML файлы из директории промптов."""
        for yaml_file in PROMPTS_DIR.glob("*.yaml"):
            self._load_file(yaml_file)
    
    def _load_file(self, file_path: Path) -> None:
        """Загружает один YAML файл в кэш."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = yaml.safe_load(f)
                if content:
                    # Используем имя файла без расширения как namespace
                    namespace = file_path.stem
                    self._cache[namespace] = content
                    self._file_mtimes[str(file_path)] = file_path.stat().st_mtime
        except Exception as e:
            logger.warning("Ошибка загрузки промптов", file_path=str(file_path), error=str(e))
    
    def _check_reload(self) -> None:
        """Проверяет и перезагружает измененные файлы."""
        if not self.auto_reload:
            return
            
        now = time.time()
        if now - self._last_check < self.reload_interval:
            return
            
        self._last_check = now
        
        for yaml_file in PROMPTS_DIR.glob("*.yaml"):
            file_path = str(yaml_file)
            current_mtime = yaml_file.stat().st_mtime
            
            if file_path not in self._file_mtimes or self._file_mtimes[file_path] < current_mtime:
                logger.debug("Перезагрузка промптов", file=yaml_file.name)
                self._load_file(yaml_file)
    
    def reload(self) -> None:
        """Принудительная перезагрузка всех промптов."""
        self._cache.clear()
        self._file_mtimes.clear()
        self._load_all_prompts()
        logger.info("Все промпты перезагружены")
    
    def get(self, key: str, **kwargs) -> str:
        """
        Получает промпт по ключу с подстановкой переменных.
        
        Args:
            key: Путь к промпту в формате "namespace.key" или "namespace.key.subkey"
            **kwargs: Переменные для подстановки в шаблон
            
        Returns:
            Отформатированный промпт
            
        Example:
            prompts.get("strategist.hierarchy_prompt", context="...", goal="...")
        """
        self._check_reload()
        
        parts = key.split(".")
        if len(parts) < 2:
            raise ValueError(f"Ключ должен быть в формате 'namespace.key': {key}")
        
        namespace = parts[0]
        if namespace not in self._cache:
            raise KeyError(f"Namespace '{namespace}' не найден. Доступные: {list(self._cache.keys())}")
        
        # Навигация по вложенной структуре
        value = self._cache[namespace]
        for part in parts[1:]:
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                raise KeyError(f"Ключ '{part}' не найден в {'.'.join(parts[:parts.index(part)+1])}")
        
        if not isinstance(value, str):
            raise TypeError(f"Значение по ключу '{key}' не является строкой: {type(value)}")
        
        # Подстановка переменных
        if kwargs:
            try:
                return value.format(**kwargs)
            except KeyError as e:
                raise KeyError(f"Отсутствует переменная {e} для промпта '{key}'")
        
        return value
    
    def get_raw(self, namespace: str) -> Optional[dict]:
        """Возвращает весь namespace как словарь."""
        self._check_reload()
        return self._cache.get(namespace)
    
    def list_prompts(self) -> dict[str, list[str]]:
        """Возвращает список всех доступных промптов."""
        self._check_reload()
        result = {}
        for namespace, content in self._cache.items():
            result[namespace] = list(content.keys()) if isinstance(content, dict) else []
        return result


# Глобальный экземпляр для удобного доступа
_manager: Optional[PromptManager] = None


def get_prompt_manager() -> PromptManager:
    """Возвращает глобальный экземпляр PromptManager."""
    global _manager
    if _manager is None:
        _manager = PromptManager()
    return _manager


def get_prompt(key: str, **kwargs) -> str:
    """
    Удобная функция для получения промпта.
    
    Использование:
        from src.prompts import get_prompt
        prompt = get_prompt("core_agent.system_prompt", context="...")
    """
    return get_prompt_manager().get(key, **kwargs)


def reload_prompts() -> None:
    """Принудительно перезагружает все промпты."""
    get_prompt_manager().reload()
