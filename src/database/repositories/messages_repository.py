from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Callable, Awaitable, Tuple

from sqlalchemy import select, delete

from src.database.models import ChatMessage, SystemState
from src.utils.logger import logger


class MessagesRepository:
    def __init__(self, session_maker) -> None:
        self._session_maker = session_maker

    async def add_message(self, message: Dict[str, Any]) -> None:
        async with self._session_maker() as s:
            s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False)))
            await s.commit()

    async def get_recent_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        import pendulum

        async with self._session_maker() as s:
            stmt = select(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit)
            result = await s.execute(stmt)
            msgs = result.scalars().all()

            result_data: List[Dict[str, Any]] = []
            for m in reversed(msgs):
                try:
                    data = json.loads(m.content_json)

                    if "timestamp" in data:
                        try:
                            dt = pendulum.parse(data["timestamp"])
                            now = pendulum.now()
                            if dt.is_same_day(now):
                                time_label = f"[Сегодня {dt.format('HH:mm')}]"
                            elif dt.is_same_day(now.subtract(days=1)):
                                time_label = f"[Вчера {dt.format('HH:mm')}]"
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
        async with self._session_maker() as s:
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
        async with self._session_maker() as s:
            await s.execute(delete(ChatMessage))
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            state = result.scalars().first()
            if state:
                state.value = "IDLE"
            await s.commit()

    async def get_message_count(self) -> int:
        async with self._session_maker() as s:
            from sqlalchemy import func
            result = await s.execute(select(func.count()).select_from(ChatMessage))
            return result.scalar() or 0

    async def compress_history(
        self,
        *,
        llm_client,
        model: str,
        keep_recent: int,
        get_last_summary_fact: Callable[[], Awaitable[Optional[Tuple[int, str]]]],
        save_summary_fact: Callable[[str], Awaitable[None]],
        delete_summary_fact: Callable[[int], Awaitable[None]],
    ) -> bool:
        async with self._session_maker() as s:
            from sqlalchemy import func
            count_result = await s.execute(select(func.count()).select_from(ChatMessage))
            total_msgs = count_result.scalar() or 0

            if total_msgs <= keep_recent + 2:
                return False

            stmt = select(ChatMessage).order_by(ChatMessage.id.asc())
            result = await s.execute(stmt)
            all_msgs = result.scalars().all()

            to_compress = all_msgs[:-keep_recent]

            if len(to_compress) < 2:
                return False

            ids_to_delete = [m.id for m in to_compress]
            conversation_text = "\n".join([
                f"{json.loads(m.content_json).get('role', 'unknown')}: {json.loads(m.content_json).get('content', '')}"
                for m in to_compress
            ])

        old_summary = await get_last_summary_fact()
        old_summary_text = old_summary[1] if old_summary else "Нет предыдущей истории."
        old_summary_id = old_summary[0] if old_summary else None

        try:
            prompt = (
                "Ты — менеджер памяти AI. Твоя задача — обновить сводку диалога.\n\n"
                f"📜 СТАРАЯ СВОДКА:\n{old_summary_text}\n\n"
                f"💬 НОВЫЕ СООБЩЕНИЯ (которые сейчас будут удалены из чата):\n{conversation_text}\n\n"
                "ЗАДАЧА: Напиши НОВУЮ единую сводку (от 3-го лица). "
                "Объедини старые знания и новые события. "
                "Сохрани ключевые факты, даты и договоренности. Убери воду."
            )

            messages = [
                {"role": "system", "content": "Ты обновляешь долгосрочную память о диалоге."},
                {"role": "user", "content": prompt},
            ]

            if hasattr(llm_client, "create_text"):
                new_summary = (await llm_client.create_text(
                    messages=messages,
                    model=model,
                    temperature=0.2,
                    max_tokens=600,
                )).strip()
            else:
                resp = await llm_client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=600,
                )
                new_summary = resp.choices[0].message.content.strip()
        except Exception as e:
            logger.warning("Ошибка LLM при сжатии истории", error=str(e))
            return False

        async with self._session_maker() as s:
            if old_summary_id:
                await delete_summary_fact(old_summary_id)

            await s.execute(delete(ChatMessage).where(ChatMessage.id.in_(ids_to_delete)))
            await s.commit()

        await save_summary_fact(new_summary)

        logger.info(
            "История сжата (Rolling Update)",
            msgs_deleted=len(to_compress),
            old_len=len(old_summary_text),
            new_len=len(new_summary),
        )
        return True
