"""
Асинхронный менеджер памяти для LifeOS.
Использует aiosqlite для неблокирующей работы с БД.
"""

import json
import os
import asyncio
import re

from src.utils.logger import logger
from typing import List, Optional, Dict, Any, Callable
from functools import lru_cache
from sqlalchemy import select, delete
from openai import AsyncOpenAI

from src.database.core import create_engine_and_session, init_db
from src.database.models import (
    UserProfile,
    UserFact,
    StrategicGoal,
    WeeklyReviewLog,
    SystemState,
    PendingAction,
)
from src.infrastructure.vector_store import VectorStoreProtocol, build_vector_store
from src.database.repositories import (
    MessagesRepository,
    FactsRepository,
    UserProfileRepository,
    NutritionRepository,
)
from src.services.profile_service import extract_profile_updates_from_text

# Подсчёт токенов для управления контекстом
try:
    import tiktoken
    TIKTOKEN_AVAILABLE = True
except ImportError:
    TIKTOKEN_AVAILABLE = False
    logger.info("tiktoken не установлен, используется приблизительный подсчёт токенов")


@lru_cache(maxsize=1)
def _get_tiktoken_encoder():
    """Возвращает кэшированный tiktoken encoder."""
    if TIKTOKEN_AVAILABLE:
        return tiktoken.get_encoding("cl100k_base")
    return None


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
    
    _init_lock = asyncio.Lock()
    _initialized = False
    
    def __init__(
        self,
        db_path: str = "lifeos.db",
        use_chroma: bool = True,
        vector_store: Optional[VectorStoreProtocol] = None,
        vector_store_factory: Optional[Callable[[str, Any, bool], VectorStoreProtocol]] = None,
    ):
        self.engine, self.async_session = create_engine_and_session(db_path)
        self._use_chroma = use_chroma
        self._db_path = db_path
        
        self.embedding_client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1"
        )
        
        self.vector_store: Optional[VectorStoreProtocol] = vector_store
        self._vector_store_factory = vector_store_factory

        self.messages_repo = MessagesRepository(self.async_session)
        self.profile_repo = UserProfileRepository(self.async_session)
        self.nutrition_repo = NutritionRepository(self.async_session)
        self.facts_repo: Optional[FactsRepository] = None
        
        self._embedding_cache: Dict[str, List[float]] = {}
        self._cache_max_size = 100
        
        # Инициализация будет выполнена лениво при первом async вызове
        # НЕ используем asyncio.create_task() здесь — event loop ещё не запущен
    
    async def _ensure_initialized(self):
        """Гарантирует инициализацию БД."""
        async with self._init_lock:
            if self._initialized:
                return
            await self._init_db()
            self._initialized = True
    
    async def _init_db(self):
        """Инициализация таблиц БД."""
        await init_db(self.engine)
        await self._init_defaults()
        
        if self.vector_store is None:
            factory = self._vector_store_factory or build_vector_store
            self.vector_store = factory(self._db_path, self.async_session, self._use_chroma)

        self.facts_repo = FactsRepository(self.async_session, self.vector_store)

        await self.vector_store.initialize()

    async def _init_defaults(self):
        """Инициализация значений по умолчанию."""
        async with self.async_session() as s:
            result = await s.execute(select(UserProfile))
            if not result.scalars().first():
                s.add(UserProfile())
            
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            if not result.scalars().first():
                s.add(SystemState(key="planning_phase", value="IDLE"))
            await s.commit()

    # --- VECTOR UTILS ---
    async def _get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """Получает эмбеддинг текста с кэшированием."""
        if not text: 
            return []
        
        cache_key = text[:200]
        if use_cache and cache_key in self._embedding_cache:
            return self._embedding_cache[cache_key]
        
        try:
            resp = await self.embedding_client.embeddings.create(
                input=text, 
                model="text-embedding-3-small"
            )
            embedding = resp.data[0].embedding
            
            if use_cache:
                if len(self._embedding_cache) >= self._cache_max_size:
                    oldest_key = next(iter(self._embedding_cache))
                    del self._embedding_cache[oldest_key]
                self._embedding_cache[cache_key] = embedding
            
            return embedding
        except Exception as e:
            logger.warning("Ошибка получения эмбеддинга", error=str(e))
            return []

    # --- STATE MANAGEMENT ---
    async def set_planning_phase(self, phase: str):
        """Устанавливает фазу планирования."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            state = result.scalars().first()
            if state:
                state.value = phase
            else:
                s.add(SystemState(key="planning_phase", value=phase))
            await s.commit()

    async def get_planning_phase(self) -> str:
        """Получает текущую фазу планирования."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            state = result.scalars().first()
            return state.value if state else "IDLE"

    # --- PENDING NUTRITION LOGS ---
    async def save_pending_nutrition(self, user_id: int, nutrition_data: Dict[str, Any]) -> None:
        """
        Сохраняет данные о еде для подтверждения.
        Перезаписывает предыдущие данные для того же пользователя.
        """
        await self._ensure_initialized()
        await self.nutrition_repo.save_pending_nutrition(user_id, nutrition_data)

    async def get_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Получает сохранённые данные о еде для пользователя."""
        await self._ensure_initialized()
        return await self.nutrition_repo.get_pending_nutrition(user_id)

    async def delete_pending_nutrition(self, user_id: int) -> bool:
        """
        Удаляет данные о еде после подтверждения или отмены.
        Возвращает True если запись была удалена.
        """
        await self._ensure_initialized()
        return await self.nutrition_repo.delete_pending_nutrition(user_id)

    async def pop_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        """
        Получает и удаляет данные о еде (аналог dict.pop).
        Атомарная операция для безопасного извлечения.
        """
        await self._ensure_initialized()
        return await self.nutrition_repo.pop_pending_nutrition(user_id)

    # --- PENDING ACTIONS (HUMAN-IN-THE-LOOP) ---
    async def save_pending_action(self, user_id: str, tool_name: str, args: dict, preview: str) -> int:
        """Сохраняет действие и возвращает его ID."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            action = PendingAction(
                user_id=str(user_id),
                tool_name=tool_name,
                tool_args_json=json.dumps(args, ensure_ascii=False),
                preview_text=preview
            )
            s.add(action)
            await s.commit()
            return action.id

    async def get_pending_action(self, action_id: int) -> Optional[PendingAction]:
        """Получает действие по ID."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(PendingAction).filter_by(id=action_id))
            return result.scalars().first()

    async def delete_pending_action(self, action_id: int):
        """Удаляет действие после выполнения или отмены."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            await s.execute(delete(PendingAction).filter_by(id=action_id))
            await s.commit()

    # --- HISTORY ---
    async def add_message(self, message: Dict[str, Any]):
        """Сохраняет сообщение."""
        await self._ensure_initialized()
        if 'timestamp' not in message:
            import pendulum
            message['timestamp'] = pendulum.now().to_iso8601_string()
        await self.messages_repo.add_message(message)
        
    async def get_recent_history(self, limit=20) -> List[Dict]:
        """Возвращает историю с временными метками."""
        await self._ensure_initialized()
        return await self.messages_repo.get_recent_history(limit)
    
    def count_tokens(self, text: str) -> int:
        """Подсчитывает количество токенов в тексте."""
        if not text:
            return 0
        encoder = _get_tiktoken_encoder()
        if encoder:
            return len(encoder.encode(text))
        return len(text) // 3
    
    async def count_history_tokens(self) -> int:
        """Подсчитывает токены во всей истории."""
        await self._ensure_initialized()
        return await self.messages_repo.count_history_tokens(self.count_tokens)

    async def clear_history(self):
        """Очищает историю сообщений."""
        await self._ensure_initialized()
        await self.messages_repo.clear_history()

    async def get_message_count(self) -> int:
        """Возвращает количество сообщений."""
        await self._ensure_initialized()
        return await self.messages_repo.get_message_count()

    async def compress_history(self, llm_client, model: str, keep_recent: int = 4) -> bool:
        """
        Сжимает историю по принципу Rolling Summary (Скользящая сводка).
        Берет Старую Сводку + Новые Сообщения -> Генерирует Новую Сводку.
        """
        await self._ensure_initialized()
        if not self.facts_repo:
            return False

        return await self.messages_repo.compress_history(
            llm_client=llm_client,
            model=model,
            keep_recent=keep_recent,
            get_last_summary_fact=self.facts_repo.get_last_conversation_summary_fact,
            save_summary_fact=lambda summary: self.save_fact(summary, category="conversation_summary"),
            delete_summary_fact=lambda fact_id: self._delete_summary_fact(fact_id),
        )

    async def get_last_conversation_summary(self) -> str:
        """Получает последнее сжатое резюме диалога."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return ""
        fact = await self.facts_repo.get_last_conversation_summary_fact()
        if fact:
            return f"🗂 **РАНЕЕ В ДИАЛОГЕ**:\n{fact[1]}"
        return ""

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

    # --- ДОБАВИТЬ ЭТОТ МЕТОД ---
    async def _sync_profile_from_text(self, text: str):
        """Пытается извлечь рост/вес из текста факта и обновить профиль."""
        try:
            updates = extract_profile_updates_from_text(text)
            if updates:
                await self.update_profile(updates)
                logger.info(f"🔄 Auto-synced profile from fact: {updates}")
                
        except Exception as e:
            logger.warning(f"Failed to sync profile from text: {e}")

    async def save_fact(self, text: str, category: str = "general"):
        """Сохраняет факт о пользователе."""
        await self._ensure_initialized()
        if not text: return
        if not self.facts_repo:
            return
        
        # 1. Пытаемся синхронизировать профиль, если факт содержит биометрию
        await self._sync_profile_from_text(text)  # <--- ВСТАВИТЬ ВЫЗОВ ЗДЕСЬ

        if category in ["planning_temp", "strategy_tactics", "planning_context"]:
            enriched_text = text
        else:
            enriched_text = self._extract_tags(text)
            
        vec = await self._get_embedding(enriched_text)
        await self.facts_repo.save_fact(enriched_text, category, vec)

    # --- ПРОФИЛЬ ---
    async def get_profile_data(self) -> dict:
        """Получает данные профиля."""
        await self._ensure_initialized()
        return await self.profile_repo.get_profile_data()

    async def get_profile_str(self) -> str:
        """Получает строковое представление профиля."""
        await self._ensure_initialized()
        profile = await self.profile_repo.get_profile_data()
        if not profile:
            return "👤 **Профиль** (не заполнен)"

        if not self.facts_repo:
            return f"👤 **Профиль** (Рост {profile['height']} см, Вес {profile['weight']} кг)"

        health_issues = await self.facts_repo.get_recent_health_issues(limit=2)
        recent_facts = await self.facts_repo.get_recent_facts(limit=5)

        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **АКТИВНЫЕ ПРОБЛЕМЫ**:\n" + "\n".join([f"- {f.fact_text}" for f in health_issues])

        fact_list = [f"- {f.fact_text}" for f in recent_facts]
        return f"👤 **Профиль** (Рост {profile['height']} см, Вес {profile['weight']} кг){issues_str}\n🧠 **Последние факты**:\n" + "\n".join(fact_list)

    async def search_relevant_facts(
        self, 
        query: str, 
        limit: int = 5, 
        category_filter: Optional[str] = None,
        min_score: float = 0.3
    ) -> str:
        """Поиск релевантных фактов по смыслу."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(query)
        if not query_vec: 
            return ""

        if not self.facts_repo:
            return ""

        facts = await self.facts_repo.search_relevant_facts(query_vec, limit, category_filter, min_score)
        if not facts:
            return "Нет релевантных фактов."

        return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in facts])

    async def update_profile(self, updates: dict):
        """Обновляет профиль пользователя."""
        await self._ensure_initialized()
        await self.profile_repo.update_profile_fields(updates)

    # --- ДОБАВИТЬ ЭТОТ МЕТОД ---
    async def get_preference(self, key: str, default: Any = None) -> Any:
        """Получает значение конкретной настройки из профиля."""
        await self._ensure_initialized()
        return await self.profile_repo.get_preference(key, default)

    async def get_all_facts_with_ids(self, limit=50) -> str:
        """Получает все факты с ID."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return "📭 База фактов пуста."

        facts = await self.facts_repo.get_all_facts_with_ids(limit=limit)
        if not facts:
            return "📭 База фактов пуста."
        report = "🧠 **Сохраненные факты**:\n"
        for f in facts:
            report += f"[ID: {f.id}] ({f.category}) {f.fact_text}\n"
        return report

    async def delete_fact(self, fact_id: int) -> str:
        """Удаляет факт по ID."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return f"⚠️ Факт с ID {fact_id} не найден."

        deleted_text = await self.facts_repo.delete_fact(fact_id)
        if deleted_text:
            return f"🗑 Факт удален: '{deleted_text}'"
        return f"⚠️ Факт с ID {fact_id} не найден."

    async def edit_fact(self, fact_id: int, new_text: str) -> str:
        """Редактирует факт."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return f"⚠️ Факт с ID {fact_id} не найден."

        vec = await self._get_embedding(new_text)
        old_text = await self.facts_repo.edit_fact(fact_id, new_text, vec)
        if old_text:
            return f"✏️ Факт обновлен.\nБыло: {old_text}\nСтало: {new_text}"
        return f"⚠️ Факт с ID {fact_id} не найден."

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> str:
        """Удаляет факты по теме."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(topic)
        if not query_vec: 
            return "⚠️ Ошибка генерации вектора."
        if not self.facts_repo:
            return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."

        fact_ids = await self.facts_repo.search_fact_ids(query_vec, min_score=threshold)
        if not fact_ids:
            return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."

        deleted_count = await self.facts_repo.delete_facts_by_ids(fact_ids)
        if deleted_count == 0:
            return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."
        return f"🗑 Удалено {deleted_count} фактов по теме '{topic}'."

    async def _clean_planning_artifacts(self) -> int:
        """Очищает временные артефакты планирования."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            stmt = select(UserFact).filter(
                (UserFact.category == 'planning_temp') | 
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

    # --- GOALS ---
    async def save_goal(self, name: str, roadmap: dict):
        """Сохраняет цель."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(goal_name=name, status="active"))
            existing = result.scalars().first()
            if existing:
                existing.roadmap_json = json.dumps(roadmap, ensure_ascii=False)
            else:
                s.add(StrategicGoal(goal_name=name, status="active", roadmap_json=json.dumps(roadmap, ensure_ascii=False)))
            await s.commit()

    async def update_active_goal_roadmap(self, new_roadmap: dict) -> bool:
        """Обновляет roadmap активной цели."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            name = new_roadmap.get('goal_name')
            if name:
                result = await s.execute(select(StrategicGoal).filter_by(goal_name=name, status="active"))
                goal = result.scalars().first()
            else:
                result = await s.execute(select(StrategicGoal).filter_by(status="active"))
                goal = result.scalars().first()
                
            if goal:
                goal.roadmap_json = json.dumps(new_roadmap, ensure_ascii=False)
                if 'goal_name' in new_roadmap:
                    goal.goal_name = new_roadmap['goal_name']
                await s.commit()
                return True
            return False

    async def get_active_goal_json(self) -> Optional[dict]:
        """Получает JSON активной цели."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(status="active"))
            goal = result.scalars().first()
            if not goal:
                return None
            try:
                return json.loads(goal.roadmap_json)
            except:
                return None

    async def get_active_goals_context(self) -> str:
        """Возвращает контекст активных целей."""
        await self._ensure_initialized()
        import pendulum
        import re
        now = pendulum.now()
        
        async with self.async_session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(status="active"))
            goals = result.scalars().all()
            
            if not goals:
                return "Нет активных стратегических целей."
            
            report = "🎯 **АКТИВНЫЕ СТРАТЕГИИ**:\n"
            for g in goals:
                try:
                    rmap = json.loads(g.roadmap_json)
                    phases = rmap.get('phases', [])
                    current_phase = phases[0]['phase_name'] if phases else 'Start'
                    report += f"🔹 **{g.goal_name}** (Этап: {current_phase})\n"
                except:
                    report += f"🔹 **{g.goal_name}**\n"
            
            stmt = select(UserFact).filter(
                UserFact.category == "strategy_tactics"
            ).order_by(UserFact.id.desc())
            result = await s.execute(stmt)
            tactics_fact = result.scalars().first()
            
            if tactics_fact:
                try:
                    raw_text = tactics_fact.fact_text.replace("ACTIVE_TACTICS_JSON: ", "")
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
            
            return report
    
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

    # --- REVIEWS ---
    async def save_weekly_review(self, start, end, focus, percent, summary, wins, blockers):
        """Сохраняет недельный обзор."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            s.add(WeeklyReviewLog(
                week_start_date=start, 
                week_end_date=end, 
                focus_area=focus, 
                completion_percentage=percent, 
                summary_text=summary, 
                key_wins=wins, 
                blockers=blockers
            ))
            await s.commit()

    async def get_month_reviews(self) -> str:
        """Получает обзоры за месяц."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            stmt = select(WeeklyReviewLog).order_by(WeeklyReviewLog.id.desc()).limit(4)
            result = await s.execute(stmt)
            reviews = result.scalars().all()
            
            if not reviews:
                return "Нет данных за месяц."
            report = ""
            for r in reversed(reviews):
                report += f"Week ({r.week_start_date}): {r.completion_percentage}% done. Wins: {r.key_wins}. Issues: {r.blockers}\n"
            return report
    
    # --- HELPER для strategist.py ---
    async def get_temp_fact(self, pattern: str) -> Optional[str]:
        """Получает временный факт по паттерну."""
        await self._ensure_initialized()
        if not self.facts_repo:
            return None
        return await self.facts_repo.get_temp_fact(pattern)
