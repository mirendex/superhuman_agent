"""
Asynchronous memory manager for LifeOS.
Uses async DB operations for non-blocking behavior.
"""

import json
import asyncio

from typing import List, Optional, Any, Callable

from src.database.core import create_engine_and_session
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
    EnergyStateRepository,
)
from src.database.dto import (
    TextResult,
    FactsListDTO,
)
from src.services.profile_service import UserProfileService
from src.services.token_service import TokenService
from src.services.embedding_service import OpenAIEmbeddingService
from src.services.message_service import compress_history as compress_messages_history
from src.protocols import EmbeddingProtocol


# ==========================================
# ASYNCHRONOUS MEMORY MANAGER
# ==========================================

class AgentMemory:
    """
    Asynchronous memory manager with vector-search support.

    Uses async SQLite access for non-blocking operations.
    ChromaDB is used when available (recommended for 500+ facts).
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
        energy_state_repo: Optional[EnergyStateRepository] = None,
        profile_service: Optional[UserProfileService] = None,
    ):
        if session_maker is None:
            self._engine, self._session_maker = create_engine_and_session(db_path)
            self._owns_engine = True
        else:
            if engine is None:
                raise ValueError("engine must be provided when session_maker is passed")
            self._engine = engine
            self._session_maker = session_maker
            self._owns_engine = False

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
        self.energy_state_repo = energy_state_repo or EnergyStateRepository(self._session_maker)
        self.facts_repo: Optional[FactsRepository] = facts_repo
        self.profile_service = profile_service or UserProfileService(self.profile_repo)

        self._init_lock = asyncio.Lock()
        self._initialized = False
        
        # Initialization is lazy and done on first async call
        # Do NOT use asyncio.create_task() here — event loop may not be running yet
    
    async def _ensure_initialized(self):
        """Ensure DB is initialized."""
        async with self._init_lock:
            if self._initialized:
                return
            await self._init_db()
            self._initialized = True

    async def ensure_initialized(self) -> None:
        """Public hook for lazy DB initialization."""
        await self._ensure_initialized()

    async def close(self) -> None:
        """Gracefully close DB resources."""
        try:
            await self._engine.dispose()
        except Exception:
            pass
    
    async def _init_db(self):
        """Initialize DB. Schema is managed by Alembic in production.
        In standalone mode (no external engine) create_all is used as a fallback."""
        if self._owns_engine:
            from src.database.models import Base
            async with self._engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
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
        """Initialize default values."""
        await self.profile_repo.ensure_default_profile()
        await self.system_state_repo.ensure_state("planning_phase", "IDLE")

    # --- VECTOR UTILS ---
    async def _get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """Get text embedding through embedding service."""
        return await self._embedding_service.get_embedding(text, use_cache=use_cache)

    def count_tokens(self, text: str) -> int:
        """Count number of tokens in text."""
        return self.token_service.count_tokens(text)

    async def compress_history(self, llm_client, model: str, keep_recent: int = 4) -> bool:
        """
        Compress history using Rolling Summary.
        Takes old summary + new messages -> generates updated summary.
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
        """Get latest compressed dialog summary."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult("")
        fact = await self.facts_repo.get_last_conversation_summary_fact()
        if fact:
            return TextResult(f"🗂 **EARLIER IN THE CONVERSATION**:\n{fact[1]}")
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
        if "pain" in lower or "injur" in lower or "doctor" in lower: tags.append("#health_issue")
        if "run" in lower or "gym" in lower or "sport" in lower: tags.append("#sport")
        if "work" in lower or "project" in lower: tags.append("#work")
        if "tired" in lower or "energy" in lower: tags.append("#state")
        return text + " " + " ".join(tags) if tags else text

    async def save_fact(self, text: str, category: str = "general") -> None:
        """Save a user fact."""
        await self._ensure_initialized()
        if not text: return
        if not self.facts_repo:
            return
        
        # 1. Try syncing profile if fact contains biometric info
        await self.profile_service.sync_profile_from_text(text)

        if category in ["planning_temp", "strategy_tactics", "planning_context"]:
            embed_text = text
        else:
            embed_text = self._extract_tags(text)

        vec = await self._get_embedding(embed_text)
        await self.facts_repo.save_fact(text, category, vec)

    # --- PROFILE ---
    async def get_profile_str(self) -> TextResult:
        """Get profile as a formatted text block."""
        await self._ensure_initialized()
        profile = await self.profile_repo.get_profile()
        if not profile:
            return TextResult("👤 **Profile** (not filled)")

        if not self.facts_repo:
            return TextResult(f"👤 **Profile** (Height {profile.height} cm, Weight {profile.weight} kg)")

        health_issues = await self.facts_repo.get_recent_health_issues(limit=2)
        recent_facts = await self.facts_repo.get_recent_facts(limit=5)

        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **ACTIVE ISSUES**:\n" + "\n".join([f"- {f.text}" for f in health_issues])

        fact_list = [f"- {f.text}" for f in recent_facts]
        return TextResult(
            f"👤 **Profile** (Height {profile.height} cm, Weight {profile.weight} kg){issues_str}\n"
            "🧠 **Recent facts**:\n" + "\n".join(fact_list)
        )

    async def search_relevant_facts(
        self, 
        query: str, 
        limit: int = 5, 
        category_filter: Optional[str] = None,
        min_score: float = 0.3
    ) -> TextResult:
        """Search semantically relevant facts."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(query)
        if not query_vec: 
            return TextResult("")

        if not self.facts_repo:
            return TextResult("")

        facts = await self.facts_repo.search_relevant_facts(query_vec, limit, category_filter, min_score)
        if not facts:
            return TextResult("No relevant facts found.")

        return TextResult("🧠 **Memory (semantic matches)**:\n" + "\n".join([f"- {t}" for t in facts]))

    async def get_all_facts_with_ids(self, limit=50) -> FactsListDTO:
        """Get all facts with IDs."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return FactsListDTO(items=[], text="📭 Fact base is empty.")

        facts = await self.facts_repo.get_all_facts_with_ids(limit=limit)
        if not facts:
            return FactsListDTO(items=[], text="📭 Fact base is empty.")
        report = "🧠 **Saved facts**:\n"
        for f in facts:
            report += f"[ID: {f.id}] ({f.category}) {f.text}\n"
        return FactsListDTO(items=facts, text=report)

    async def delete_fact(self, fact_id: int) -> TextResult:
        """Delete fact by ID."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult(f"⚠️ Fact with ID {fact_id} not found.")

        deleted_text = await self.facts_repo.delete_fact(fact_id)
        if deleted_text:
            return TextResult(f"🗑 Fact deleted: '{deleted_text}'")
        return TextResult(f"⚠️ Fact with ID {fact_id} not found.")

    async def edit_fact(self, fact_id: int, new_text: str) -> TextResult:
        """Edit fact."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return TextResult(f"⚠️ Fact with ID {fact_id} not found.")

        vec = await self._get_embedding(new_text)
        old_text = await self.facts_repo.edit_fact(fact_id, new_text, vec)
        if old_text:
            return TextResult(f"✏️ Fact updated.\nBefore: {old_text}\nAfter: {new_text}")
        return TextResult(f"⚠️ Fact with ID {fact_id} not found.")

    async def find_facts_by_topic(self, topic: str, threshold: float = 0.85) -> List[tuple[int, str]]:
        """Return (id, text) of the facts that forget_topic would delete."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return []
        query_vec = await self._get_embedding(topic)
        if not query_vec:
            return []
        fact_ids = await self.facts_repo.search_fact_ids(query_vec, min_score=threshold)
        return await self.facts_repo.get_fact_texts(fact_ids)

    async def delete_facts_by_ids(self, fact_ids: List[int], topic: str) -> TextResult:
        """Delete exactly the given facts (the ones shown in the approval preview)."""
        await self._ensure_initialized()
        if not self.facts_repo or not fact_ids:
            return TextResult(f"🤷‍♂️ No facts found for topic '{topic}'.")
        existing = await self.facts_repo.get_fact_texts(fact_ids)
        deleted_count = await self.facts_repo.delete_facts_by_ids([fid for fid, _ in existing])
        if deleted_count == 0:
            return TextResult(f"🤷‍♂️ No facts found for topic '{topic}'.")
        return TextResult(f"🗑 Deleted {deleted_count} facts for topic '{topic}'.")

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> TextResult:
        """Delete facts by topic."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(topic)
        if not query_vec: 
            return TextResult("⚠️ Vector generation error.")
        if not self.facts_repo:
            return TextResult(f"🤷‍♂️ No facts found for topic '{topic}'.")

        fact_ids = await self.facts_repo.search_fact_ids(query_vec, min_score=threshold)
        if not fact_ids:
            return TextResult(f"🤷‍♂️ No facts found for topic '{topic}'.")

        deleted_count = await self.facts_repo.delete_facts_by_ids(fact_ids)
        if deleted_count == 0:
            return TextResult(f"🤷‍♂️ No facts found for topic '{topic}'.")
        return TextResult(f"🗑 Deleted {deleted_count} facts for topic '{topic}'.")

    async def get_active_goals_context(self) -> TextResult:
        """Return context of active goals."""
        await self._ensure_initialized()
        import pendulum
        now = pendulum.now()

        goals = await self.goals_repo.get_active_goals()
        if not goals:
            return TextResult("No active strategic goals.")

        report = "🎯 **ACTIVE STRATEGIES**:\n"
        for g in goals:
            phases = g.roadmap.get("phases", []) if g.roadmap else []
            current_phase = phases[0].get("phase_name") if phases else "Start"
            report += f"🔹 **{g.goal_name}** (Phase: {current_phase})\n"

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
                month_name = data.get('month_name', 'Current month')

                if weeks:
                    report += f"\n⚔️ **TACTICS ({month_name})**:\n"

                    current_week_idx = self._find_current_week_index(weeks, now)

                    for i, w in enumerate(weeks):
                        week_dates = w.get('week_dates', f'Week {i+1}')
                        week_goal = w.get('week_goal', '')

                        if i == current_week_idx:
                            report += f"📅 **{week_dates}** ← CURRENT\n"
                            report += f"   🎯 Goal: {week_goal}\n"
                            for task in w.get('key_tasks', []):
                                report += f"   ▫️ {task}\n"
                        else:
                            status = "✅" if i < current_week_idx else "⏳"
                            report += f"{status} {week_dates}: {week_goal}\n"

            except Exception as e:
                report += f"\n(Tactics read error: {e})"

        return TextResult(report)
    
    def _find_current_week_index(self, weeks: list, now) -> int:
        """Find the current week index by date range."""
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
        """Get month review summaries."""
        await self._ensure_initialized()
        reviews = await self.reviews_repo.get_recent_reviews(limit=4)
        if not reviews:
            return TextResult("No monthly data.")
        report = ""
        for r in reversed(reviews):
            report += f"Week ({r.week_start_date}): {r.completion_percentage}% done. Wins: {r.key_wins}. Issues: {r.blockers}\n"
        return TextResult(report)
    
    
