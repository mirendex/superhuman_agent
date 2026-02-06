from __future__ import annotations

import json
from typing import Any, Optional, Dict

from sqlalchemy import select

from src.database.models import UserProfile


class UserProfileRepository:
    def __init__(self, session_maker) -> None:
        self._session_maker = session_maker

    async def get_profile_data(self) -> Dict[str, Any]:
        async with self._session_maker() as s:
            result = await s.execute(select(UserProfile))
            profile = result.scalars().first()
            if not profile:
                return {"height": 0, "weight": 0}
            return {"height": profile.height, "weight": profile.weight}

    async def update_profile_fields(self, updates: Dict[str, Any]) -> None:
        async with self._session_maker() as s:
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

    async def get_preference(self, key: str, default: Any = None) -> Any:
        async with self._session_maker() as s:
            result = await s.execute(select(UserProfile))
            profile = result.scalars().first()
            if not profile or not profile.preferences:
                return default

            try:
                prefs = json.loads(profile.preferences)
                return prefs.get(key, default)
            except Exception:
                return default
