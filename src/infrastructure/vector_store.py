import asyncio
import json
from typing import List, Optional, Protocol, Tuple

import numpy as np
from sqlalchemy import select

from src.database.models import UserFact
from src.utils.logger import logger

try:
    import chromadb
    from chromadb.config import Settings

    CHROMADB_AVAILABLE = True
except ImportError:
    CHROMADB_AVAILABLE = False


class VectorStoreProtocol(Protocol):
    async def initialize(self) -> None:
        ...

    async def add_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        ...

    async def update_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        ...

    async def delete_fact(self, fact_id: int) -> None:
        ...

    async def delete_facts(self, fact_ids: List[int]) -> None:
        ...

    async def search(
        self,
        query_vec: List[float],
        limit: int,
        category_filter: Optional[str],
        min_score: float,
    ) -> List[str]:
        ...

    async def search_entries(
        self,
        query_vec: List[float],
        limit: Optional[int],
        category_filter: Optional[str],
        min_score: float,
    ) -> List[Tuple[int, str, float]]:
        ...


def batch_cosine_similarity(query_vec: List[float], vectors: List[List[float]]) -> np.ndarray:
    if not vectors:
        return np.array([])

    query = np.array(query_vec)
    matrix = np.array(vectors)

    query_norm = query / np.linalg.norm(query)
    matrix_norms = matrix / np.linalg.norm(matrix, axis=1, keepdims=True)

    return np.dot(matrix_norms, query_norm)


class ChromaVectorStore:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._client = None
        self._collection = None

    async def initialize(self) -> None:
        if not CHROMADB_AVAILABLE:
            return
        await asyncio.to_thread(self._init_sync)

    def _init_sync(self) -> None:
        try:
            chroma_path = self._db_path.replace(".db", "_chroma")
            self._client = chromadb.PersistentClient(
                path=chroma_path,
                settings=Settings(anonymized_telemetry=False),
            )
            self._collection = self._client.get_or_create_collection(
                name="user_facts",
                metadata={"hnsw:space": "cosine"},
            )
            logger.info("ChromaDB инициализирован", path=chroma_path)
        except Exception as e:
            logger.warning("Ошибка инициализации ChromaDB", error=str(e))
            self._client = None
            self._collection = None

    async def add_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        if not self._collection or not embedding:
            return
        try:
            self._collection.add(
                ids=[str(fact_id)],
                embeddings=[embedding],
                documents=[text],
                metadatas=[{"category": category}],
            )
        except Exception as e:
            logger.warning("Ошибка синхронизации с ChromaDB", error=str(e))

    async def update_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        if not self._collection or not embedding:
            return
        try:
            self._collection.update(
                ids=[str(fact_id)],
                embeddings=[embedding],
                documents=[text],
                metadatas=[{"category": category}],
            )
        except Exception as e:
            logger.warning("Ошибка обновления в ChromaDB", fact_id=fact_id, error=str(e))

    async def delete_fact(self, fact_id: int) -> None:
        if not self._collection:
            return
        try:
            self._collection.delete(ids=[str(fact_id)])
        except Exception as e:
            logger.warning("Ошибка удаления из ChromaDB", fact_id=fact_id, error=str(e))

    async def delete_facts(self, fact_ids: List[int]) -> None:
        if not self._collection or not fact_ids:
            return
        try:
            self._collection.delete(ids=[str(fid) for fid in fact_ids])
        except Exception as e:
            logger.warning("Ошибка пакетного удаления из ChromaDB", ids_count=len(fact_ids), error=str(e))

    async def search(
        self,
        query_vec: List[float],
        limit: int,
        category_filter: Optional[str],
        min_score: float,
    ) -> List[str]:
        entries = await self.search_entries(query_vec, limit, category_filter, min_score)
        return [entry[1] for entry in entries]

    async def search_entries(
        self,
        query_vec: List[float],
        limit: Optional[int],
        category_filter: Optional[str],
        min_score: float,
    ) -> List[Tuple[int, str, float]]:
        if not self._collection:
            return []
        try:
            where_filter = {"category": category_filter} if category_filter else None
            if limit is None:
                limit = self._collection.count()
            results = self._collection.query(
                query_embeddings=[query_vec],
                n_results=limit,
                where=where_filter,
                include=["documents", "distances", "ids"],
            )
            if not results.get("documents") or not results["documents"][0]:
                return []

            entries: List[Tuple[int, str, float]] = []
            for doc_id, doc, dist in zip(
                results["ids"][0],
                results["documents"][0],
                results["distances"][0],
            ):
                similarity = 1 - dist
                if similarity >= min_score:
                    try:
                        fact_id = int(doc_id)
                    except (TypeError, ValueError):
                        continue
                    entries.append((fact_id, doc, float(similarity)))
            return entries
        except Exception as e:
            logger.warning("Ошибка поиска в ChromaDB", error=str(e))
            return []


class NumpyVectorStore:
    def __init__(self, session_maker) -> None:
        self._session_maker = session_maker

    async def initialize(self) -> None:
        return None

    async def add_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        return None

    async def update_fact(self, fact_id: int, embedding: List[float], text: str, category: str) -> None:
        return None

    async def delete_fact(self, fact_id: int) -> None:
        return None

    async def delete_facts(self, fact_ids: List[int]) -> None:
        return None

    async def search(
        self,
        query_vec: List[float],
        limit: int,
        category_filter: Optional[str],
        min_score: float,
    ) -> List[str]:
        entries = await self.search_entries(query_vec, limit, category_filter, min_score)
        return [entry[1] for entry in entries]

    async def search_entries(
        self,
        query_vec: List[float],
        limit: Optional[int],
        category_filter: Optional[str],
        min_score: float,
    ) -> List[Tuple[int, str, float]]:
        async with self._session_maker() as s:
            stmt = select(UserFact).filter(
                UserFact.embedding_json.isnot(None),
                UserFact.category != "planning_temp",
            )

            if category_filter:
                stmt = stmt.filter(UserFact.category == category_filter)

            result = await s.execute(stmt)
            all_facts = result.scalars().all()

            if not all_facts:
                return []

            vectors = [json.loads(f.embedding_json) for f in all_facts]
            similarities = batch_cosine_similarity(query_vec, vectors)

            results_list: List[Tuple[int, str, float]] = []
            for i, score in enumerate(similarities):
                if score >= min_score:
                    results_list.append((all_facts[i].id, all_facts[i].fact_text, float(score)))

            results_list.sort(key=lambda x: x[2], reverse=True)

            if limit is None:
                return results_list
            return results_list[:limit]


def build_vector_store(
    db_path: str,
    session_maker,
    use_chroma: bool = True,
) -> VectorStoreProtocol:
    if use_chroma and CHROMADB_AVAILABLE:
        return ChromaVectorStore(db_path)

    if use_chroma and not CHROMADB_AVAILABLE:
        logger.info("ChromaDB не установлен, используется SQLite + numpy для векторного поиска")

    return NumpyVectorStore(session_maker)
