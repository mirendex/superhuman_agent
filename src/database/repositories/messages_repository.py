from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Callable

from sqlalchemy import select, delete, func

from src.database.models import ChatMessage, SystemState
from src.database.repositories.base import BaseRepository


class MessagesRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def add_message(self, message: Dict[str, Any]) -> None:
        async with self._session() as s:
            s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False)))
            await s.commit()

    async def get_recent_history(self, limit: int = 20, include_time_labels: bool = True) -> List[Dict[str, Any]]:
        import pendulum

        async with self._session() as s:
            stmt = select(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit)
            result = await s.execute(stmt)
            msgs = result.scalars().all()

            result_data: List[Dict[str, Any]] = []
            for m in reversed(msgs):
                try:
                    data = json.loads(m.content_json)

                    if "timestamp" in data and include_time_labels:
                        try:
                            dt = pendulum.parse(data["timestamp"])
                            now = pendulum.now()
                            if dt.is_same_day(now):
                                time_label = f"[Today {dt.format('HH:mm')}]"
                            elif dt.is_same_day(now.subtract(days=1)):
                                time_label = f"[Yesterday {dt.format('HH:mm')}]"
                            else:
                                time_label = f"[{dt.format('DD.MM HH:mm')}]"

                            role = data.get("role")
                            content = data.get("content")

                            if role and content:
                                if role == "user":
                                    data["content"] = f"{time_label} {content}"
                        except Exception:
                            pass

                    data.pop("timestamp", None)
                    result_data.append(data)
                except Exception:
                    result_data.append(json.loads(m.content_json))

            return result_data

    async def count_history_tokens(self, token_counter: Callable[[str], int]) -> int:
        async with self._session() as s:
            result = await s.execute(select(ChatMessage))
            messages = result.scalars().all()

            if not messages:
                return 0

            total_tokens = 0
            for msg in messages:
                try:
                    data = json.loads(msg.content_json)
                    role = data.get("role", "")
                    content = data.get("content", "")
                    total_tokens += 4
                    total_tokens += token_counter(role)
                    total_tokens += token_counter(content)
                except Exception:
                    total_tokens += token_counter(msg.content_json or "")

            return total_tokens

    async def clear_history(self) -> None:
        async with self._session() as s:
            await s.execute(delete(ChatMessage))
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            state = result.scalars().first()
            if state:
                state.value = "IDLE"
            await s.commit()

    async def get_message_count(self) -> int:
        async with self._session() as s:
            from sqlalchemy import func
            result = await s.execute(select(func.count()).select_from(ChatMessage))
            return result.scalar() or 0

    async def get_all_messages(self) -> List[ChatMessage]:
        async with self._session() as s:
            stmt = select(ChatMessage).order_by(ChatMessage.id.asc())
            result = await s.execute(stmt)
            return result.scalars().all()

    async def delete_messages_by_ids(self, ids: List[int]) -> None:
        if not ids:
            return
        async with self._session() as s:
            await s.execute(delete(ChatMessage).where(ChatMessage.id.in_(ids)))
            await s.commit()

    async def count_user_messages_since(self, since: datetime) -> int:
        """Count how many messages with role='user' were added after `since` (UTC)."""
        async with self._session() as s:
            result = await s.execute(
                select(func.count())
                .select_from(ChatMessage)
                .where(ChatMessage.role == "user")
                .where(ChatMessage.created_at >= since)
            )
            return result.scalar() or 0
