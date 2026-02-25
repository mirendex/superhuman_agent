from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional

from sqlalchemy import select

from src.database.models import DailyEnergyState
from src.database.repositories.base import BaseRepository


class EnergyStateRepository(BaseRepository):
    """Repository for daily energy / burnout snapshots."""

    async def save_metrics(self, date: str, **kwargs: Any) -> DailyEnergyState:
        """
        UPSERT daily energy metrics.

        If a record for *date* already exists it is updated with the supplied
        keyword arguments; otherwise a new row is created.

        Args:
            date: Date string in ``YYYY-MM-DD`` format (primary key).
            **kwargs: Any column values to set / update
                      (``base_score``, ``hrv_rmssd``, ``resting_hr``, etc.).
        """
        async with self._session() as s:
            result = await s.execute(
                select(DailyEnergyState).filter_by(date=date)
            )
            entity = result.scalars().first()

            if entity is None:
                entity = DailyEnergyState(date=date, **kwargs)
                s.add(entity)
            else:
                for key, value in kwargs.items():
                    setattr(entity, key, value)

            await s.commit()
            await s.refresh(entity)
            return entity

    async def get_14_days_trend(self) -> List[DailyEnergyState]:
        """Return energy-state records for the last 14 calendar days, ordered by date ASC."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
        async with self._session() as s:
            result = await s.execute(
                select(DailyEnergyState)
                .where(DailyEnergyState.date >= cutoff)
                .order_by(DailyEnergyState.date.asc())
            )
            return list(result.scalars().all())

    async def get_by_date(self, date: str) -> Optional[DailyEnergyState]:
        """Return a single record by date string (``YYYY-MM-DD``)."""
        async with self._session() as s:
            result = await s.execute(
                select(DailyEnergyState).filter_by(date=date)
            )
            return result.scalars().first()
