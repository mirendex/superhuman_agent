"""
Асинхронный менеджер памяти для LifeOS.
Использует aiosqlite для неблокирующей работы с БД.
"""

import json
import asyncio
import inspect

from src.utils.logger import logger
from sqlalchemy import text
from typing import List, Optional, Dict, Any, Callable

from src.database.core import create_engine_and_session, init_db
from src.infrastructure.vector_store import VectorStoreProtocol
from src.database.repositories import (
    MessagesRepository,
    FactsRepository,
    UserProfileRepository,
    NutritionRepository,
    SystemStateRepository,
    PendingActionsRepository,
    GoalsRepository,
    ReviewsRepository,
    CheckinsRepository,
)
from src.database.dto import (
    TextResult,
    FactsListDTO,
    FactDTO,
)
from src.services.profile_service import UserProfileService
from src.services.token_service import TokenService
from src.services.embedding_service import OpenAIEmbeddingService
from src.services.message_service import compress_history as compress_messages_history
from src.protocols import EmbeddingProtocol


# ==========================================
# АСИНХРОННЫЙ МЕНЕДЖЕР ПАМЯТИ
# ==========================================

class AgentMemory:
    """
    Асинхронный менеджер памяти с поддержкой векторного поиска.
    
    Использует aiosqlite для неблокирующей работы с SQLite.
    ChromaDB используется если установлен (рекомендуется для 500+ фактов).
    """
    
    SEARCH_CATEGORIES = {
        'health': ['health', 'fitness', 'medical'],
        'work': ['work', 'project', 'career'],
        'goals': ['goals', 'planning', 'strategy'],
        'general': ['general', 'preferences']
    }
    
    def __init__(
        self,
        db_path: str = "lifeos.db",
        use_chroma: bool = True,
        vector_store: Optional[VectorStoreProtocol] = None,
        vector_store_factory: Optional[Callable[[str, Any, bool], VectorStoreProtocol]] = None,
        token_service: Optional[TokenService] = None,
        embedding_service: Optional[EmbeddingProtocol] = None,
        session_maker: Optional[Callable[[], Any]] = None,
        engine: Optional[Any] = None,
        messages_repo: Optional[MessagesRepository] = None,
        profile_repo: Optional[UserProfileRepository] = None,
        nutrition_repo: Optional[NutritionRepository] = None,
        facts_repo: Optional[FactsRepository] = None,
        system_state_repo: Optional[SystemStateRepository] = None,
        pending_actions_repo: Optional[PendingActionsRepository] = None,
        goals_repo: Optional[GoalsRepository] = None,
        reviews_repo: Optional[ReviewsRepository] = None,
        checkins_repo: Optional[CheckinsRepository] = None,
        profile_service: Optional[UserProfileService] = None,
    ):
        if session_maker is None:
            self._engine, self._session_maker = create_engine_and_session(db_path)
        else:
            if engine is None:
                raise ValueError("engine must be provided when session_maker is passed")
            self._engine = engine
            self._session_maker = session_maker

        self._use_chroma = use_chroma
        self._db_path = db_path

        self._embedding_service = embedding_service or OpenAIEmbeddingService()

        self._vector_store: Optional[VectorStoreProtocol] = vector_store
        self._vector_store_factory = vector_store_factory
        self.token_service = token_service or TokenService()

        self.messages_repo = messages_repo or MessagesRepository(self._session_maker)
        self.profile_repo = profile_repo or UserProfileRepository(self._session_maker)
        self.nutrition_repo = nutrition_repo or NutritionRepository(self._session_maker)
        self.system_state_repo = system_state_repo or SystemStateRepository(self._session_maker)
        self.pending_actions_repo = pending_actions_repo or PendingActionsRepository(self._session_maker)
        self.goals_repo = goals_repo or GoalsRepository(self._session_maker)
        self.reviews_repo = reviews_repo or ReviewsRepository(self._session_maker)
        self.checkins_repo = checkins_repo or CheckinsRepository(self._session_maker)
        self.facts_repo: Optional[FactsRepository] = facts_repo
        self.profile_service = profile_service or UserProfileService(self.profile_repo)

        self._init_lock = asyncio.Lock()
        self._initialized = False
        
        # Инициализация будет выполнена лениво при первом async вызове
        # НЕ используем asyncio.create_task() здесь — event loop ещё не запущен
    
    async def _ensure_initialized(self):
        """Гарантирует инициализацию БД."""
        async with self._init_lock:
            if self._initialized:
                return
            await self._init_db()
            self._initialized = True

    async def ensure_initialized(self) -> None:
        """Публичный хук для ленивой инициализации БД."""
        await self._ensure_initialized()

    async def close(self) -> None:
        """Корректно закрывает ресурсы БД."""
        try:
            await self._engine.dispose()
        except Exception:
            pass
    
    async def _init_db(self):
        """Инициализация таблиц БД."""
        await init_db(self._engine)
        await self._ensure_pending_actions_batch_id()
        await self._init_defaults()

        if self.facts_repo is None:
            self.facts_repo = await FactsRepository.create(
                self._session_maker,
                db_path=self._db_path,
                use_chroma=self._use_chroma,
                vector_store=self._vector_store,
                vector_store_factory=self._vector_store_factory,
            )

    async def _init_defaults(self):
        """Инициализация значений по умолчанию."""
        await self.profile_repo.ensure_default_profile()
        await self.system_state_repo.ensure_state("planning_phase", "IDLE")

    async def _ensure_pending_actions_batch_id(self) -> None:
        """Ленивое обновление схемы для pending_actions.batch_id (без миграций)."""
        async with self._engine.begin() as conn:
            result = await conn.execute(text("PRAGMA table_info(pending_actions)"))
            rows = result.fetchall()
            if inspect.isawaitable(rows):
                rows = await rows
            columns = [row[1] for row in rows]
            if "batch_id" not in columns:
                await conn.execute(text("ALTER TABLE pending_actions ADD COLUMN batch_id VARCHAR"))

    # --- VECTOR UTILS ---
    async def _get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """Получает эмбеддинг текста через сервис."""
        return await self._embedding_service.get_embedding(text, use_cache=use_cache)

    def count_tokens(self, text: str) -> int:
        """Подсчитывает количество токенов в тексте."""
        return self.token_service.count_tokens(text)

    async def compress_history(self, llm_client, model: str, keep_recent: int = 4) -> bool:
        """
        Сжимает историю по принципу Rolling Summary (Скользящая сводка).
        Берет Старую Сводку + Новые Сообщения -> Генерирует Новую Сводку.
        """
        await self._ensure_initialized()
        if not self.facts_repo:
            return False

        return await compress_messages_history(
            messages_repo=self.messages_repo,
            llm_client=llm_client,
            model=model,
            keep_recent=keep_recent,
            get_last_summary_fact=self.facts_repo.get_last_conversation_summary_fact,
            save_summary_fact=lambda summary: self.save_fact(summary, category="conversation_summary"),
            delete_summary_fact=lambda fact_id: self._delete_summary_fact(fact_id),
        )

    async def get_last_conversation_summary(self) -> TextResult:
        """Получает последнее сжатое резюме диалога."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult("")
        fact = await self.facts_repo.get_last_conversation_summary_fact()
        if fact:
            return TextResult(f"🗂 **РАНЕЕ В ДИАЛОГЕ**:\n{fact[1]}")
        return TextResult("")

    async def _delete_summary_fact(self, fact_id: int) -> None:
        if not self.facts_repo:
            return
        await self.facts_repo.delete_fact(fact_id)

    # --- FACTS ---
    def _extract_tags(self, text: str) -> str:
        if not text: return ""
        tags = []
        lower = text.lower()
        if "бол" in lower or "травм" in lower or "врач" in lower: tags.append("#health_issue")
        if "бег" in lower or "зал" in lower or "спорт" in lower: tags.append("#sport")
        if "работ" in lower or "проект" in lower: tags.append("#work")
        if "устал" in lower or "энерги" in lower: tags.append("#state")
        return text + " " + " ".join(tags) if tags else text

    async def save_fact(self, text: str, category: str = "general") -> None:
        """Сохраняет факт о пользователе."""
        await self._ensure_initialized()
        if not text: return
        if not self.facts_repo:
            return
        
        # 1. Пытаемся синхронизировать профиль, если факт содержит биометрию
        await self.profile_service.sync_profile_from_text(text)

        if category in ["planning_temp", "strategy_tactics", "planning_context"]:
            enriched_text = text
        else:
            enriched_text = self._extract_tags(text)
            
        vec = await self._get_embedding(enriched_text)
        await self.facts_repo.save_fact(enriched_text, category, vec)

    # --- ПРОФИЛЬ ---
    async def get_profile_str(self) -> TextResult:
        """Получает строковое представление профиля."""
        await self._ensure_initialized()
        profile = await self.profile_repo.get_profile()
        if not profile:
            return TextResult("👤 **Профиль** (не заполнен)")

        if not self.facts_repo:
            return TextResult(f"👤 **Профиль** (Рост {profile.height} см, Вес {profile.weight} кг)")

        health_issues = await self.facts_repo.get_recent_health_issues(limit=2)
        recent_facts = await self.facts_repo.get_recent_facts(limit=5)

        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **АКТИВНЫЕ ПРОБЛЕМЫ**:\n" + "\n".join([f"- {f.text}" for f in health_issues])

        fact_list = [f"- {f.text}" for f in recent_facts]
        return TextResult(
            f"👤 **Профиль** (Рост {profile.height} см, Вес {profile.weight} кг){issues_str}\n"
            "🧠 **Последние факты**:\n" + "\n".join(fact_list)
        )

    async def search_relevant_facts(
        self, 
        query: str, 
        limit: int = 5, 
        category_filter: Optional[str] = None,
        min_score: float = 0.3
    ) -> TextResult:
        """Поиск релевантных фактов по смыслу."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(query)
        if not query_vec: 
            return TextResult("")

        if not self.facts_repo:
            return TextResult("")

        facts = await self.facts_repo.search_relevant_facts(query_vec, limit, category_filter, min_score)
        if not facts:
            return TextResult("Нет релевантных фактов.")

        return TextResult("🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in facts]))

    async def get_all_facts_with_ids(self, limit=50) -> FactsListDTO:
        """Получает все факты с ID."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return FactsListDTO(items=[], text="📭 База фактов пуста.")

        facts = await self.facts_repo.get_all_facts_with_ids(limit=limit)
        if not facts:
            return FactsListDTO(items=[], text="📭 База фактов пуста.")
        report = "🧠 **Сохраненные факты**:\n"
        for f in facts:
            report += f"[ID: {f.id}] ({f.category}) {f.text}\n"
        return FactsListDTO(items=facts, text=report)

    async def delete_fact(self, fact_id: int) -> TextResult:
        """Удаляет факт по ID."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult(f"⚠️ Факт с ID {fact_id} не найден.")

        deleted_text = await self.facts_repo.delete_fact(fact_id)
        if deleted_text:
            return TextResult(f"🗑 Факт удален: '{deleted_text}'")
        return TextResult(f"⚠️ Факт с ID {fact_id} не найден.")

    async def edit_fact(self, fact_id: int, new_text: str) -> TextResult:
        """Редактирует факт."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult(f"⚠️ Факт с ID {fact_id} не найден.")

        vec = await self._get_embedding(new_text)
        old_text = await self.facts_repo.edit_fact(fact_id, new_text, vec)
        if old_text:
            return TextResult(f"✏️ Факт обновлен.\nБыло: {old_text}\nСтало: {new_text}")
        return TextResult(f"⚠️ Факт с ID {fact_id} не найден.")

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> TextResult:
        """Удаляет факты по теме."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(topic)
        if not query_vec: 
            return TextResult("⚠️ Ошибка генерации вектора.")
        if not self.facts_repo:
            return TextResult(f"🤷‍♂️ Фактов по теме '{topic}' не найдено.")

        fact_ids = await self.facts_repo.search_fact_ids(query_vec, min_score=threshold)
        if not fact_ids:
            return TextResult(f"🤷‍♂️ Фактов по теме '{topic}' не найдено.")

        deleted_count = await self.facts_repo.delete_facts_by_ids(fact_ids)
        if deleted_count == 0:
            return TextResult(f"🤷‍♂️ Фактов по теме '{topic}' не найдено.")
        return TextResult(f"🗑 Удалено {deleted_count} фактов по теме '{topic}'.")

    async def get_active_goals_context(self) -> TextResult:
        """Возвращает контекст активных целей."""
        await self._ensure_initialized()
        import pendulum
        now = pendulum.now()

        goals = await self.goals_repo.get_active_goals()
        if not goals:
            return TextResult("Нет активных стратегических целей.")

        report = "🎯 **АКТИВНЫЕ СТРАТЕГИИ**:\n"
        for g in goals:
            phases = g.roadmap.get("phases", []) if g.roadmap else []
            current_phase = phases[0].get("phase_name") if phases else "Start"
            report += f"🔹 **{g.goal_name}** (Этап: {current_phase})\n"

        tactics_text = None
        if self.facts_repo:
            tactics_text = await self.facts_repo.get_latest_fact_by_category("strategy_tactics")

        if tactics_text:
            try:
                raw_text = tactics_text.replace("ACTIVE_TACTICS_JSON: ", "")
                if raw_text.rfind('}') != -1:
                    raw_text = raw_text[:raw_text.rfind('}') + 1]
                data = json.loads(raw_text)
                weeks = data.get('weeks', [])
                month_name = data.get('month_name', 'Текущий месяц')

                if weeks:
                    report += f"\n⚔️ **ТАКТИКА ({month_name})**:\n"

                    current_week_idx = self._find_current_week_index(weeks, now)

                    for i, w in enumerate(weeks):
                        week_dates = w.get('week_dates', f'Неделя {i+1}')
                        week_goal = w.get('week_goal', '')

                        if i == current_week_idx:
                            report += f"📅 **{week_dates}** ← ТЕКУЩАЯ\n"
                            report += f"   🎯 Цель: {week_goal}\n"
                            for task in w.get('key_tasks', []):
                                report += f"   ▫️ {task}\n"
                        else:
                            status = "✅" if i < current_week_idx else "⏳"
                            report += f"{status} {week_dates}: {week_goal}\n"

            except Exception as e:
                report += f"\n(Ошибка чтения тактики: {e})"

        return TextResult(report)
    
    def _find_current_week_index(self, weeks: list, now) -> int:
        """Находит индекс текущей недели по датам."""
        import re
        
        current_day = now.day
        current_month = now.month
        
        for i, w in enumerate(weeks):
            week_dates = w.get('week_dates', '')
            
            match = re.search(r'(\d{1,2})\.(\d{1,2})\s*[-–]\s*(\d{1,2})\.(\d{1,2})', week_dates)
            if match:
                start_day, start_month = int(match.group(1)), int(match.group(2))
                end_day, end_month = int(match.group(3)), int(match.group(4))
                
                if start_month <= current_month <= end_month:
                    if start_month == end_month:
                        if start_day <= current_day <= end_day:
                            return i
                    elif current_month == start_month and current_day >= start_day:
                        return i
                    elif current_month == end_month and current_day <= end_day:
                        return i
                    elif start_month < current_month < end_month:
                        return i
                continue
            
            match = re.search(r'(\d{1,2})\s*[-–]\s*(\d{1,2})', week_dates)
            if match:
                start_day, end_day = int(match.group(1)), int(match.group(2))
                if start_day <= current_day <= end_day:
                    return i
        
        return 0

    async def get_month_reviews(self) -> TextResult:
        """Получает обзоры за месяц."""
        await self._ensure_initialized()
        reviews = await self.reviews_repo.get_recent_reviews(limit=4)
        if not reviews:
            return TextResult("Нет данных за месяц.")
        report = ""
        for r in reversed(reviews):
            report += f"Week ({r.week_start_date}): {r.completion_percentage}% done. Wins: {r.key_wins}. Issues: {r.blockers}\n"
        return TextResult(report)
    
    
