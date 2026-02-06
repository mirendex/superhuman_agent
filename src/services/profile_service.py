from __future__ import annotations

import re
from typing import Dict, Any, Optional

from src.utils.logger import logger
from src.database.repositories import UserProfileRepository


def extract_profile_updates_from_text(text: str) -> Dict[str, Any]:
    if not text:
        return {}

    updates: Dict[str, Any] = {}

    height_match = re.search(r"(?:рост|height)[\s:-]*(\d{2,3})", text, re.IGNORECASE)
    if height_match:
        updates["height"] = int(height_match.group(1))

    weight_match = re.search(r"(?:вес|weight)[\s:-]*(\d{2,3}(?:[.,]\d)?)", text, re.IGNORECASE)
    if weight_match:
        updates["weight"] = float(weight_match.group(1).replace(",", "."))

    return updates


class UserProfileService:
    def __init__(self, profile_repo: UserProfileRepository) -> None:
        self._profile_repo = profile_repo

    async def sync_profile_from_text(self, text: str) -> Optional[Dict[str, Any]]:
        """Извлекает биометрию из текста и обновляет профиль."""
        try:
            updates = extract_profile_updates_from_text(text)
            if not updates:
                return None
            await self._profile_repo.update_profile_fields(updates)
            logger.info(f"🔄 Auto-synced profile from fact: {updates}")
            return updates
        except Exception as e:
            logger.warning(f"Failed to sync profile from text: {e}")
            return None
