from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select, delete

from src.database.models import PendingNutritionLog
from src.database.repositories.base import BaseRepository


class NutritionRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def save_pending_nutrition(self, user_id: int, nutrition_data: Dict[str, Any]) -> None:
        async with self._session() as s:
            result = await s.execute(
                select(PendingNutritionLog).filter_by(user_id=user_id)
            )
            existing = result.scalars().first()

            if existing:
                existing.nutrition_data_json = json.dumps(nutrition_data, ensure_ascii=False)
                existing.created_at = datetime.now(timezone.utc)
            else:
                s.add(PendingNutritionLog(
                    user_id=user_id,
                    nutrition_data_json=json.dumps(nutrition_data, ensure_ascii=False)
                ))
            await s.commit()

    async def get_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        async with self._session() as s:
            result = await s.execute(
                select(PendingNutritionLog).filter_by(user_id=user_id)
            )
            pending = result.scalars().first()

            if pending:
                return json.loads(pending.nutrition_data_json)
            return None

    async def delete_pending_nutrition(self, user_id: int) -> bool:
        async with self._session() as s:
            result = await s.execute(delete(PendingNutritionLog).filter_by(user_id=user_id))
            await s.commit()
            return result.rowcount > 0

    async def pop_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        async with self._session() as s:
            result = await s.execute(
                select(PendingNutritionLog).filter_by(user_id=user_id)
            )
            pending = result.scalars().first()

            if pending:
                data = json.loads(pending.nutrition_data_json)
                await s.execute(delete(PendingNutritionLog).filter_by(user_id=user_id))
                await s.commit()
                return data
            return None
