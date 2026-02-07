from __future__ import annotations

import json
from typing import Any, Optional, Dict

from sqlalchemy import select

from src.database.models import UserProfile
from src.database.dto import ProfileDTO
from src.database.repositories.base import BaseRepository


class UserProfileRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def ensure_default_profile(self) -> None:
        async with self._session() as s:
            result = await s.execute(select(UserProfile))
            if not result.scalars().first():
                s.add(UserProfile())
            await s.commit()

    async def get_profile(self) -> ProfileDTO:
        async with self._session() as s:
            result = await s.execute(select(UserProfile))
            profile = result.scalars().first()
            if not profile:
                return ProfileDTO(height=0, weight=0)

            prefs: Dict[str, Any] = {}
            if profile.preferences:
                try:
                    prefs = json.loads(profile.preferences)
                except Exception:
                    prefs = {}

            return ProfileDTO(
                height=profile.height or 0,
                weight=profile.weight or 0,
                equipment=profile.equipment,
                preferences=prefs,
            )

    async def update_profile_fields(self, updates: Dict[str, Any]) -> None:
        async with self._session() as s:
            result = await s.execute(select(UserProfile))
            profile = result.scalars().first()
            if not profile:
                return

            if "height" in updates:
                profile.height = updates["height"]
            if "weight" in updates:
                profile.weight = updates["weight"]
            if "equipment" in updates:
                profile.equipment = updates["equipment"]

            current_prefs = json.loads(profile.preferences) if profile.preferences else {}

            if "preference_key" in updates:
                key = updates["preference_key"]
                val = updates["preference_val"]
                current_prefs[key] = val
                profile.preferences = json.dumps(current_prefs, ensure_ascii=False)

            await s.commit()

    async def reset_profile(self) -> None:
        async with self._session() as s:
            result = await s.execute(select(UserProfile))
            profile = result.scalars().first()
            if not profile:
                return

            profile.height = 0
            profile.weight = 0.0
            profile.equipment = "[]"
            profile.preferences = json.dumps({}, ensure_ascii=False)
            await s.commit()

    async def get_preference(self, key: str, default: Any = None) -> Any:
        profile = await self.get(UserProfile)
        if not profile or not profile.preferences:
            return default

        try:
            prefs = json.loads(profile.preferences)
            return prefs.get(key, default)
        except Exception:
            return default
