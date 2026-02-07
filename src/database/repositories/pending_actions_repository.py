from __future__ import annotations

import json
from typing import Optional

from sqlalchemy import select, delete

from src.database.models import PendingAction
from src.services.action_service import PendingActionData
from src.database.repositories.base import BaseRepository


class PendingActionsRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def save_action(
        self,
        user_id: str,
        tool_name: str,
        args: dict,
        preview: str,
        batch_id: str | None = None,
    ) -> int:
        async with self._session() as s:
            action = PendingAction(
                user_id=str(user_id),
                batch_id=batch_id,
                tool_name=tool_name,
                tool_args_json=json.dumps(args, ensure_ascii=False),
                preview_text=preview,
            )
            s.add(action)
            await s.commit()
            return action.id

    async def get_action(self, action_id: int) -> Optional[PendingActionData]:
        action = await self.get(PendingAction, id=action_id)

        if not action:
            return None

        return PendingActionData(
            id=action.id,
            user_id=action.user_id,
            batch_id=action.batch_id,
            tool_name=action.tool_name,
            tool_args=json.loads(action.tool_args_json),
            preview_text=action.preview_text or "",
        )

    async def count_actions_by_batch(self, batch_id: str) -> int:
        async with self._session() as s:
            result = await s.execute(select(PendingAction).filter_by(batch_id=batch_id))
            return len(result.scalars().all())

    async def find_duplicate_action(
        self,
        user_id: str,
        tool_name: str,
        args: dict,
        batch_id: str | None = None,
    ) -> Optional[int]:
        async with self._session() as s:
            query = select(PendingAction).filter_by(user_id=str(user_id), tool_name=tool_name)
            if batch_id is not None:
                query = query.filter_by(batch_id=batch_id)
            result = await s.execute(query)
            actions = result.scalars().all()

            for action in actions:
                try:
                    existing_args = json.loads(action.tool_args_json)
                except json.JSONDecodeError:
                    continue
                if existing_args == args:
                    return action.id

        return None

    async def delete_action(self, action_id: int) -> None:
        async with self._session() as s:
            await s.execute(delete(PendingAction).filter_by(id=action_id))
            await s.commit()

    async def clear_all(self) -> int:
        async with self._session() as s:
            result = await s.execute(delete(PendingAction))
            await s.commit()
            return result.rowcount or 0
