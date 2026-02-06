from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, Optional, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


T = TypeVar("T")


class BaseRepository:
    def __init__(self, session_maker) -> None:
        self._session_maker = session_maker

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        async with self._session_maker() as s:
            yield s

    async def add(self, entity: T, *, commit: bool = True, flush: bool = False) -> T:
        async with self._session() as s:
            s.add(entity)
            if flush:
                await s.flush()
            if commit:
                await s.commit()
            return entity

    async def get(self, model: type[T], **filters: Any) -> Optional[T]:
        async with self._session() as s:
            result = await s.execute(select(model).filter_by(**filters))
            return result.scalars().first()

    async def update(self, model: type[T], filters: Dict[str, Any], values: Dict[str, Any]) -> bool:
        async with self._session() as s:
            result = await s.execute(select(model).filter_by(**filters))
            entity = result.scalars().first()
            if not entity:
                return False
            for key, value in values.items():
                setattr(entity, key, value)
            await s.commit()
            return True
