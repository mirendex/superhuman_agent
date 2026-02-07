from __future__ import annotations

from typing import List

from sqlalchemy import select, delete

from src.database.models import WeeklyReviewLog
from src.database.dto import WeeklyReviewDTO
from src.database.repositories.base import BaseRepository


class ReviewsRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def save_weekly_review(
        self,
        *,
        start: str,
        end: str,
        focus: str,
        percent: int,
        summary: str,
        wins: str,
        blockers: str,
    ) -> None:
        async with self._session() as s:
            s.add(
                WeeklyReviewLog(
                    week_start_date=start,
                    week_end_date=end,
                    focus_area=focus,
                    completion_percentage=percent,
                    summary_text=summary,
                    key_wins=wins,
                    blockers=blockers,
                )
            )
            await s.commit()

    async def get_recent_reviews(self, limit: int = 4) -> List[WeeklyReviewDTO]:
        async with self._session() as s:
            stmt = select(WeeklyReviewLog).order_by(WeeklyReviewLog.id.desc()).limit(limit)
            result = await s.execute(stmt)
            reviews = result.scalars().all()

        return [
            WeeklyReviewDTO(
                week_start_date=r.week_start_date,
                week_end_date=r.week_end_date,
                completion_percentage=r.completion_percentage,
                key_wins=r.key_wins,
                blockers=r.blockers,
                summary_text=r.summary_text,
            )
            for r in reviews
        ]

    async def clear_all(self) -> int:
        async with self._session() as s:
            result = await s.execute(delete(WeeklyReviewLog))
            await s.commit()
            return result.rowcount or 0
