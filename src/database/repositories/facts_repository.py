from __future__ import annotations

import json
from typing import List, Optional, Tuple, Callable, Any

from sqlalchemy import select, delete, or_

from src.database.models import UserFact
from src.database.dto import FactDTO
from src.infrastructure.vector_store import VectorStoreProtocol, build_vector_store
from src.database.repositories.base import BaseRepository


class FactsRepository(BaseRepository):
    def __init__(self, session_maker, vector_store: VectorStoreProtocol) -> None:
        super().__init__(session_maker)
        self._vector_store = vector_store

    @classmethod
    async def create(
        cls,
        session_maker,
        *,
        db_path: str,
        use_chroma: bool = True,
        vector_store: Optional[VectorStoreProtocol] = None,
        vector_store_factory: Optional[Callable[[str, Any, bool], VectorStoreProtocol]] = None,
    ) -> "FactsRepository":
        if vector_store is None:
            factory = vector_store_factory or build_vector_store
            vector_store = factory(db_path, session_maker, use_chroma)

        await vector_store.initialize()
        return cls(session_maker, vector_store)

    async def save_fact(self, text: str, category: str, embedding: Optional[List[float]]) -> Optional[int]:
        async with self._session() as s:
            stmt = select(UserFact).filter(UserFact.fact_text == text)
            result = await s.execute(stmt)
            if result.scalars().first():
                return None

            new_fact = UserFact(
                fact_text=text,
                category=category,
                embedding_json=json.dumps(embedding) if embedding else None,
            )
            s.add(new_fact)
            await s.flush()
            await s.commit()

            if embedding:
                await self._vector_store.add_fact(new_fact.id, embedding, text, category)

            return new_fact.id

    async def search_relevant_facts(
        self,
        query_vec: List[float],
        limit: int,
        category_filter: Optional[str],
        min_score: float,
    ) -> List[str]:
        return await self._vector_store.search(query_vec, limit, category_filter, min_score)

    async def search_fact_ids(
        self,
        query_vec: List[float],
        min_score: float,
        category_filter: Optional[str] = None,
    ) -> List[int]:
        entries = await self._vector_store.search_entries(query_vec, None, category_filter, min_score)
        candidate_ids = [entry[0] for entry in entries]
        if not candidate_ids:
            return []

        async with self._session() as s:
            stmt = select(UserFact.id).filter(
                UserFact.id.in_(candidate_ids),
                UserFact.category != "planning_temp",
            )
            result = await s.execute(stmt)
            return [row[0] for row in result.all()]

    async def get_fact_texts(self, fact_ids: List[int]) -> List[Tuple[int, str]]:
        if not fact_ids:
            return []
        async with self._session() as s:
            stmt = (
                select(UserFact.id, UserFact.fact_text)
                .where(UserFact.id.in_(fact_ids))
                .order_by(UserFact.id.asc())
            )
            result = await s.execute(stmt)
            return [(row[0], row[1]) for row in result.all()]

    async def delete_facts_by_ids(self, fact_ids: List[int]) -> int:
        if not fact_ids:
            return 0
        async with self._session() as s:
            await s.execute(delete(UserFact).where(UserFact.id.in_(fact_ids)))
            await s.commit()

        await self._vector_store.delete_facts(fact_ids)
        return len(fact_ids)

    async def delete_all_except_categories(self, keep_categories: List[str]) -> int:
        keep_categories = keep_categories or []
        async with self._session() as s:
            if keep_categories:
                condition = or_(
                    UserFact.category.is_(None),
                    UserFact.category.notin_(keep_categories)
                )
                stmt = select(UserFact.id).where(condition)
            else:
                stmt = select(UserFact.id)

            result = await s.execute(stmt)
            fact_ids = [row[0] for row in result.all()]
            if not fact_ids:
                return 0

            await s.execute(delete(UserFact).where(UserFact.id.in_(fact_ids)))
            await s.commit()

        await self._vector_store.delete_facts(fact_ids)
        return len(fact_ids)

    async def delete_fact(self, fact_id: int) -> Optional[str]:
        async with self._session() as s:
            result = await s.execute(select(UserFact).filter_by(id=fact_id))
            fact = result.scalars().first()
            if not fact:
                return None
            deleted_text = fact.fact_text
            await s.delete(fact)
            await s.flush()
            await s.commit()

        await self._vector_store.delete_fact(fact_id)
        return deleted_text

    async def edit_fact(self, fact_id: int, new_text: str, embedding: Optional[List[float]]) -> Optional[str]:
        async with self._session() as s:
            result = await s.execute(select(UserFact).filter_by(id=fact_id))
            fact = result.scalars().first()
            if not fact:
                return None

            old_text = fact.fact_text
            fact.fact_text = new_text
            fact.embedding_json = json.dumps(embedding) if embedding else None
            await s.flush()
            await s.commit()

        if embedding:
            await self._vector_store.update_fact(
                fact_id,
                embedding,
                new_text,
                fact.category or "general",
            )

        return old_text

    async def get_all_facts_with_ids(self, limit: int = 50) -> List[FactDTO]:
        async with self._session() as s:
            stmt = select(UserFact).order_by(UserFact.id.desc()).limit(limit)
            result = await s.execute(stmt)
            facts = result.scalars().all()

        return [
            FactDTO(id=f.id, category=f.category or "general", text=f.fact_text)
            for f in facts
        ]

    async def get_recent_facts(self, limit: int = 5) -> List[FactDTO]:
        async with self._session() as s:
            stmt = select(UserFact).filter(
                UserFact.category.notin_([
                    "planning_temp",
                    "strategy_tactics",
                    "planning_context",
                    "conversation_summary",
                ])
            ).order_by(UserFact.id.desc()).limit(limit)
            result = await s.execute(stmt)
            facts = result.scalars().all()

        return [
            FactDTO(id=f.id, category=f.category or "general", text=f.fact_text)
            for f in facts
        ]

    async def get_recent_health_issues(self, limit: int = 2) -> List[FactDTO]:
        async with self._session() as s:
            stmt = select(UserFact).filter(
                UserFact.fact_text.like("%#health_issue%"),
                UserFact.category.notin_([
                    "planning_temp",
                    "strategy_tactics",
                    "planning_context",
                    "conversation_summary",
                ]),
            ).order_by(UserFact.id.desc()).limit(limit)
            result = await s.execute(stmt)
            facts = result.scalars().all()

        return [
            FactDTO(id=f.id, category=f.category or "general", text=f.fact_text)
            for f in facts
        ]

    async def get_latest_fact_by_category(self, category: str) -> Optional[str]:
        async with self._session() as s:
            stmt = select(UserFact).filter(
                UserFact.category == category
            ).order_by(UserFact.id.desc()).limit(1)
            result = await s.execute(stmt)
            fact = result.scalars().first()
            return fact.fact_text if fact else None

    async def delete_planning_artifacts(self) -> int:
        async with self._session() as s:
            stmt = select(UserFact).filter(
                (UserFact.category == "planning_temp") |
                (UserFact.fact_text.like("TEMP_HIERARCHY%")) |
                (UserFact.fact_text.like("TEMP_ROADMAP%"))
            )
            result = await s.execute(stmt)
            artifacts = result.scalars().all()
            count = len(artifacts)
            for art in artifacts:
                await s.delete(art)
            await s.commit()
            return count

    async def get_last_conversation_summary_fact(self) -> Optional[Tuple[int, str]]:
        async with self._session() as s:
            stmt = (
                select(UserFact)
                .filter_by(category="conversation_summary")
                .order_by(UserFact.id.desc())
                .limit(1)
            )
            result = await s.execute(stmt)
            fact = result.scalars().first()
            if fact:
                return fact.id, fact.fact_text
            return None

    async def get_temp_fact(self, pattern: str) -> Optional[str]:
        async with self._session() as s:
            escaped_pattern = (
                pattern
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            stmt = (
                select(UserFact)
                .filter(UserFact.fact_text.like(escaped_pattern + "%", escape="\\"))
                .order_by(UserFact.id.desc())
            )
            result = await s.execute(stmt)
            fact = result.scalars().first()
            return fact.fact_text if fact else None
