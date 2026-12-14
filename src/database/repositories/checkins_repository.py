from __future__ import annotations

from typing import List

from sqlalchemy import delete, select, update

from src.database.models import AgentCheckIn
from src.database.repositories.base import BaseRepository


class CheckinsRepository(BaseRepository):
    async def add_checkin(self, schedule: str, context: str) -> AgentCheckIn:
        async with self._session() as s:
            checkin = AgentCheckIn(cron_schedule=schedule, context=context)
            s.add(checkin)
            await s.commit()
            await s.refresh(checkin)
            return checkin

    async def get_all_active(self) -> List[AgentCheckIn]:
        async with self._session() as s:
            result = await s.execute(select(AgentCheckIn).filter_by(is_active=True))
            return list(result.scalars().all())

    async def get_all(self) -> List[AgentCheckIn]:
        async with self._session() as s:
            result = await s.execute(select(AgentCheckIn).order_by(AgentCheckIn.id.asc()))
            return list(result.scalars().all())

    async def get_checkin(self, checkin_id: int) -> AgentCheckIn | None:
        async with self._session() as s:
            return await s.get(AgentCheckIn, checkin_id)

    async def update_checkin(self, checkin_id: int, **kwargs) -> bool:
        async with self._session() as s:
            stmt = (
                update(AgentCheckIn)
                .where(AgentCheckIn.id == checkin_id)
                .values(**kwargs)
            )
            result = await s.execute(stmt)
            await s.commit()
            return (result.rowcount or 0) > 0

    async def delete_checkin(self, checkin_id: int) -> bool:
        async with self._session() as s:
            result = await s.execute(delete(AgentCheckIn).where(AgentCheckIn.id == checkin_id))
            await s.commit()
            return (result.rowcount or 0) > 0
