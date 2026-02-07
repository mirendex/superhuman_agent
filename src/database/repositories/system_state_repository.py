from __future__ import annotations

from typing import Optional

from sqlalchemy import select, delete

from src.database.models import SystemState
from src.database.repositories.base import BaseRepository


class SystemStateRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def ensure_state(self, key: str, default_value: str) -> None:
        async with self._session() as s:
            result = await s.execute(select(SystemState).filter_by(key=key))
            state = result.scalars().first()
            if not state:
                s.add(SystemState(key=key, value=default_value))
            await s.commit()

    async def set_state(self, key: str, value: str) -> None:
        async with self._session() as s:
            result = await s.execute(select(SystemState).filter_by(key=key))
            state = result.scalars().first()
            if state:
                state.value = value
            else:
                s.add(SystemState(key=key, value=value))
            await s.commit()

    async def get_state(self, key: str, default: str = "") -> str:
        state = await self.get(SystemState, key=key)
        return state.value if state else default

    async def reset_all(self, defaults: Optional[dict[str, str]] = None) -> None:
        defaults = defaults or {"planning_phase": "IDLE"}
        async with self._session() as s:
            await s.execute(delete(SystemState))
            for key, value in defaults.items():
                s.add(SystemState(key=key, value=value))
            await s.commit()
