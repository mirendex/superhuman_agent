from __future__ import annotations

from typing import Optional

from sqlalchemy import select

from src.database.models import SystemState


class SystemStateRepository:
    def __init__(self, session_maker) -> None:
        self._session_maker = session_maker

    async def ensure_state(self, key: str, default_value: str) -> None:
        async with self._session_maker() as s:
            result = await s.execute(select(SystemState).filter_by(key=key))
            state = result.scalars().first()
            if not state:
                s.add(SystemState(key=key, value=default_value))
            await s.commit()

    async def set_state(self, key: str, value: str) -> None:
        async with self._session_maker() as s:
            result = await s.execute(select(SystemState).filter_by(key=key))
            state = result.scalars().first()
            if state:
                state.value = value
            else:
                s.add(SystemState(key=key, value=value))
            await s.commit()

    async def get_state(self, key: str, default: str = "") -> str:
        async with self._session_maker() as s:
            result = await s.execute(select(SystemState).filter_by(key=key))
            state = result.scalars().first()
            return state.value if state else default
