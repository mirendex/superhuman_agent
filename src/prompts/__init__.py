"""
Prompt loading module from YAML files.
Supports hot reload for fast iteration.
"""

import os
import yaml
from pathlib import Path
from typing import Any, Optional
from functools import lru_cache
import time
from src.utils.logger import logger

# Prompts directory
PROMPTS_DIR = Path(__file__).parent


class PromptManager:
    """
    Prompt manager with hot reload support.

    Usage:
        prompts = PromptManager()
        system_prompt = prompts.get("core_agent.system_prompt")
        formatted = prompts.get("strategist.hierarchy_prompt", context="...", goal="...")
    """
    
    def __init__(self, auto_reload: bool = True, reload_interval: int = 30):
        """
        Args:
            auto_reload: Enable automatic reload on file changes
            reload_interval: Minimum change-check interval (seconds)
        """
        self._cache: dict[str, dict] = {}
        self._file_mtimes: dict[str, float] = {}
        self._last_check: float = 0
        self.auto_reload = auto_reload
        self.reload_interval = reload_interval
        self._load_all_prompts()
    
    def _load_all_prompts(self) -> None:
        """Load all YAML files from the prompts directory."""
        for yaml_file in PROMPTS_DIR.glob("*.yaml"):
            self._load_file(yaml_file)
    
    def _load_file(self, file_path: Path) -> None:
        """Load one YAML file into cache."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = yaml.safe_load(f)
                if content:
                    # Use file name without extension as namespace
                    namespace = file_path.stem
                    self._cache[namespace] = content
                    self._file_mtimes[str(file_path)] = file_path.stat().st_mtime
        except Exception as e:
            logger.warning("Prompt loading error", file_path=str(file_path), error=str(e))
    
    def _check_reload(self) -> None:
        """Check and reload changed files."""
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
                logger.debug("Reloading prompts", file=yaml_file.name)
                self._load_file(yaml_file)
    
    def reload(self) -> None:
        """Force-reload all prompts."""
        self._cache.clear()
        self._file_mtimes.clear()
        self._load_all_prompts()
        logger.info("All prompts reloaded")
    
    def get(self, key: str, **kwargs) -> str:
        """
        Get prompt by key with variable substitution.

        Args:
            key: Prompt path in format "namespace.key" or "namespace.key.subkey"
            **kwargs: Variables to substitute into template

        Returns:
            Formatted prompt

        Example:
            prompts.get("strategist.hierarchy_prompt", context="...", goal="...")
        """
        self._check_reload()
        
        parts = key.split(".")
        if len(parts) < 2:
            raise ValueError(f"Key must be in format 'namespace.key': {key}")
        
        namespace = parts[0]
        if namespace not in self._cache:
            raise KeyError(f"Namespace '{namespace}' not found. Available: {list(self._cache.keys())}")
        
        # Navigate nested structure
        value = self._cache[namespace]
        for part in parts[1:]:
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                raise KeyError(f"Key '{part}' not found in {'.'.join(parts[:parts.index(part)+1])}")
        
        if not isinstance(value, str):
            raise TypeError(f"Value for key '{key}' is not a string: {type(value)}")
        
        # Variable substitution
        if kwargs:
            try:
                return value.format(**kwargs)
            except KeyError as e:
                raise KeyError(f"Missing variable {e} for prompt '{key}'")
        
        return value
    
    def get_raw(self, namespace: str) -> Optional[dict]:
        """Return full namespace as a dictionary."""
        self._check_reload()
        return self._cache.get(namespace)
    
    def list_prompts(self) -> dict[str, list[str]]:
        """Return a list of all available prompts."""
        self._check_reload()
        result = {}
        for namespace, content in self._cache.items():
            result[namespace] = list(content.keys()) if isinstance(content, dict) else []
        return result


# Global instance for convenient access
_manager: Optional[PromptManager] = None


def get_prompt_manager() -> PromptManager:
    """Return global PromptManager instance."""
    global _manager
    if _manager is None:
        _manager = PromptManager()
    return _manager


def get_prompt(key: str, **kwargs) -> str:
    """
    Convenience function for prompt retrieval.

    Usage:
        from src.prompts import get_prompt
        prompt = get_prompt("core_agent.system_prompt", context="...")
    """
    return get_prompt_manager().get(key, **kwargs)


def reload_prompts() -> None:
    """Force-reload all prompts."""
    get_prompt_manager().reload()
