"""
Асинхронный менеджер памяти для LifeOS.
Использует aiosqlite для неблокирующей работы с БД.
"""

import json
import os
import asyncio
import numpy as np
from datetime import datetime
import re  # <--- Не забудьте добавить import re в начало файла

from src.utils.logger import logger
from typing import List, Optional, Dict, Any
from functools import lru_cache
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import Column, Integer, String, Text, DateTime, Float, select, delete
from sqlalchemy.orm import declarative_base
from openai import AsyncOpenAI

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


# Опциональная поддержка ChromaDB
try:
    import chromadb
    from chromadb.config import Settings
    CHROMADB_AVAILABLE = True
except ImportError:
    CHROMADB_AVAILABLE = False
    logger.info("ChromaDB не установлен, используется SQLite + numpy для векторного поиска")

Base = declarative_base()

# ==========================================
# ТАБЛИЦЫ
# ==========================================

class UserProfile(Base):
    __tablename__ = 'user_profile'
    id = Column(Integer, primary_key=True)
    height = Column(Integer, default=0)
    weight = Column(Float, default=0.0)
    equipment = Column(Text, default="[]")
    preferences = Column(Text, default="{}")

class UserFact(Base):
    __tablename__ = 'user_facts'
    id = Column(Integer, primary_key=True)
    category = Column(String)
    fact_text = Column(String)
    embedding_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

class StrategicGoal(Base):
    __tablename__ = 'strategic_goals'
    id = Column(Integer, primary_key=True)
    goal_name = Column(String)
    status = Column(String, default="active")
    roadmap_json = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class WeeklyReviewLog(Base):
    __tablename__ = 'weekly_reviews'
    id = Column(Integer, primary_key=True)
    week_start_date = Column(String)
    week_end_date = Column(String)
    focus_area = Column(String)
    completion_percentage = Column(Integer)
    summary_text = Column(Text)
    key_wins = Column(Text)
    blockers = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class ChatMessage(Base):
    __tablename__ = 'chat_history'
    id = Column(Integer, primary_key=True)
    role = Column(String)
    content_json = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

class SystemState(Base):
    __tablename__ = 'system_state'
    key = Column(String, primary_key=True)
    value = Column(String)


class PendingNutritionLog(Base):
    """Временное хранилище данных о еде между отправкой фото и подтверждением."""
    __tablename__ = 'pending_nutrition_logs'
    user_id = Column(Integer, primary_key=True)
    nutrition_data_json = Column(Text)  # JSON с данными о еде
    created_at = Column(DateTime, default=datetime.utcnow)

# === NEW TABLE FOR HUMAN-IN-THE-LOOP ===
class PendingAction(Base):
    """
    Хранит отложенные действия (Drafts), требующие подтверждения пользователя.
    """
    __tablename__ = 'pending_actions'
    id = Column(Integer, primary_key=True)
    user_id = Column(String) # Telegram ID
    tool_name = Column(String)
    tool_args_json = Column(Text)
    preview_text = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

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
    
    def __init__(self, db_path="lifeos.db", use_chroma: bool = True):
        self.engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}', echo=False)
        self.async_session = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )
        
        self.UserProfile_cls = UserProfile
        self._use_chroma = use_chroma
        self._db_path = db_path
        
        self.embedding_client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1"
        )
        
        self.chroma_client = None
        self.chroma_collection = None
        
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
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await self._init_defaults()
        
        if CHROMADB_AVAILABLE and self._use_chroma:
            await asyncio.to_thread(self._init_chromadb_sync, self._db_path)
    
    def _init_chromadb_sync(self, db_path: str):
        """Инициализирует ChromaDB (синхронно, в отдельном потоке)."""
        try:
            chroma_path = db_path.replace('.db', '_chroma')
            self.chroma_client = chromadb.PersistentClient(
                path=chroma_path,
                settings=Settings(anonymized_telemetry=False)
            )
            self.chroma_collection = self.chroma_client.get_or_create_collection(
                name="user_facts",
                metadata={"hnsw:space": "cosine"}
            )
            logger.info("ChromaDB инициализирован", path=chroma_path)
        except Exception as e:
            logger.warning("Ошибка инициализации ChromaDB", error=str(e))
            self.chroma_client = None
            self.chroma_collection = None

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

    def _cosine_similarity(self, vec_a: List[float], vec_b: List[float]) -> float:
        """Вычисляет косинусное сходство."""
        a = np.array(vec_a)
        b = np.array(vec_b)
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
    
    def _batch_cosine_similarity(self, query_vec: List[float], vectors: List[List[float]]) -> np.ndarray:
        """Батчевое вычисление косинусного сходства."""
        if not vectors:
            return np.array([])
        
        query = np.array(query_vec)
        matrix = np.array(vectors)
        
        query_norm = query / np.linalg.norm(query)
        matrix_norms = matrix / np.linalg.norm(matrix, axis=1, keepdims=True)
        
        return np.dot(matrix_norms, query_norm)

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
        async with self.async_session() as s:
            result = await s.execute(
                select(PendingNutritionLog).filter_by(user_id=user_id)
            )
            existing = result.scalars().first()
            
            if existing:
                existing.nutrition_data_json = json.dumps(nutrition_data, ensure_ascii=False)
                existing.created_at = datetime.utcnow()
            else:
                s.add(PendingNutritionLog(
                    user_id=user_id,
                    nutrition_data_json=json.dumps(nutrition_data, ensure_ascii=False)
                ))
            await s.commit()

    async def get_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Получает сохранённые данные о еде для пользователя."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(
                select(PendingNutritionLog).filter_by(user_id=user_id)
            )
            pending = result.scalars().first()
            
            if pending:
                return json.loads(pending.nutrition_data_json)
            return None

    async def delete_pending_nutrition(self, user_id: int) -> bool:
        """
        Удаляет данные о еде после подтверждения или отмены.
        Возвращает True если запись была удалена.
        """
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(delete(PendingNutritionLog).filter_by(user_id=user_id))
            await s.commit()
            return result.rowcount > 0

    async def pop_pending_nutrition(self, user_id: int) -> Optional[Dict[str, Any]]:
        """
        Получает и удаляет данные о еде (аналог dict.pop).
        Атомарная операция для безопасного извлечения.
        """
        await self._ensure_initialized()
        async with self.async_session() as s:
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
        
        async with self.async_session() as s:
            s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False)))
            await s.commit()
        
    async def get_recent_history(self, limit=20) -> List[Dict]:
        """Возвращает историю с временными метками."""
        await self._ensure_initialized()
        import pendulum
        
        async with self.async_session() as s:
            stmt = select(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit)
            result = await s.execute(stmt)
            msgs = result.scalars().all()
            
            result_data = []
            for m in reversed(msgs):
                try:
                    data = json.loads(m.content_json)
                    
                    if 'timestamp' in data:
                        try:
                            dt = pendulum.parse(data['timestamp'])
                            now = pendulum.now()
                            if dt.is_same_day(now):
                                time_label = f"[Сегодня {dt.format('HH:mm')}]"
                            elif dt.is_same_day(now.subtract(days=1)):
                                time_label = f"[Вчера {dt.format('HH:mm')}]"
                            else:
                                time_label = f"[{dt.format('DD.MM HH:mm')}]"
                            
                            role = data.get('role')
                            content = data.get('content')
                            
                            if role and content:
                                # Добавляем время ТОЛЬКО к сообщениям пользователя
                                if role == 'user':
                                    data['content'] = f"{time_label} {content}"
                                # Сообщения ассистента оставляем как есть (clean raw output)
                        except:
                            pass
                    
                    data.pop('timestamp', None)
                    result_data.append(data)
                except:
                    result_data.append(json.loads(m.content_json))
            
            return result_data
    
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
        async with self.async_session() as s:
            result = await s.execute(select(ChatMessage))
            messages = result.scalars().all()
            
            if not messages:
                return 0
            
            total_tokens = 0
            for msg in messages:
                try:
                    data = json.loads(msg.content_json)
                    role = data.get('role', '')
                    content = data.get('content', '')
                    total_tokens += 4
                    total_tokens += self.count_tokens(role)
                    total_tokens += self.count_tokens(content)
                except:
                    total_tokens += self.count_tokens(msg.content_json or "")
            
            return total_tokens

    async def clear_history(self):
        """Очищает историю сообщений."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            await s.execute(delete(ChatMessage))
            result = await s.execute(select(SystemState).filter_by(key="planning_phase"))
            state = result.scalars().first()
            if state:
                state.value = "IDLE"
            await s.commit()

    async def get_message_count(self) -> int:
        """Возвращает количество сообщений."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            from sqlalchemy import func
            result = await s.execute(select(func.count()).select_from(ChatMessage))
            return result.scalar() or 0

    async def compress_history(self, llm_client, model: str, keep_recent: int = 4) -> bool:
        """
        Сжимает историю по принципу Rolling Summary (Скользящая сводка).
        Берет Старую Сводку + Новые Сообщения -> Генерирует Новую Сводку.
        """
        await self._ensure_initialized()
        
        async with self.async_session() as s:
            # 1. Проверяем количество сообщений
            from sqlalchemy import func
            count_result = await s.execute(select(func.count()).select_from(ChatMessage))
            total_msgs = count_result.scalar() or 0
            
            if total_msgs <= keep_recent + 2:
                return False
            
            # 2. Выбираем сообщения для сжатия (все, кроме последних keep_recent)
            stmt = select(ChatMessage).order_by(ChatMessage.id.asc())
            result = await s.execute(stmt)
            all_msgs = result.scalars().all()
            to_compress = all_msgs[:-keep_recent] if keep_recent > 0 else all_msgs
            
            if len(to_compress) < 2:
                return False
            
            # 3. Формируем текст новых сообщений
            conversation_text = ""
            ids_to_delete = []
            for msg in to_compress:
                ids_to_delete.append(msg.id)
                try:
                    data = json.loads(msg.content_json)
                    role = data.get('role', 'unknown')
                    content = data.get('content', '')[:2000] # Ограничиваем длину одного сообщения
                    conversation_text += f"{role}: {content}\n"
                except:
                    pass
            
            # Обрезаем, если слишком много текста
            if len(conversation_text) > 6000:
                conversation_text = conversation_text[:6000] + "\n...[обрезано]..."
    
            # 4. Получаем ПРЕДЫДУЩУЮ сводку (UserFact)
            fact_stmt = (
                select(UserFact)
                .filter_by(category="conversation_summary")
                .order_by(UserFact.id.desc())
                .limit(1)
            )
            fact_result = await s.execute(fact_stmt)
            old_summary_fact = fact_result.scalars().first()
            
            old_summary_text = old_summary_fact.fact_text if old_summary_fact else "Нет предыдущей истории."
            old_summary_id = old_summary_fact.id if old_summary_fact else None
    
        # 5. Генерируем новую сводку через LLM (вне транзакции БД)
        try:
            prompt = (
                f"Ты — менеджер памяти AI. Твоя задача — обновить сводку диалога.\n\n"
                f"📜 СТАРАЯ СВОДКА:\n{old_summary_text}\n\n"
                f"💬 НОВЫЕ СООБЩЕНИЯ (которые сейчас будут удалены из чата):\n{conversation_text}\n\n"
                f"ЗАДАЧА: Напиши НОВУЮ единую сводку (от 3-го лица). "
                f"Объедини старые знания и новые события. "
                f"Сохрани ключевые факты, даты и договоренности. Убери воду."
            )
    
            resp = await llm_client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "Ты обновляешь долгосрочную память о диалоге."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=600
            )
            new_summary = resp.choices[0].message.content.strip()
    
        except Exception as e:
            logger.warning("Ошибка LLM при сжатии истории", error=str(e))
            return False
        
        # 6. Обновляем БД: Удаляем старую сводку и старые сообщения
        async with self.async_session() as s:
            # Удаляем старый факт-сводку, чтобы не копились дубли
            if old_summary_id:
                await s.execute(delete(UserFact).where(UserFact.id == old_summary_id))
            
            # Удаляем сжатые сообщения
            await s.execute(delete(ChatMessage).where(ChatMessage.id.in_(ids_to_delete)))
            await s.commit()
        
        # 7. Сохраняем НОВУЮ сводку как факт
        await self.save_fact(new_summary, category="conversation_summary")
        
        logger.info(
            "История сжата (Rolling Update)",
            msgs_deleted=len(to_compress),
            old_len=len(old_summary_text),
            new_len=len(new_summary)
        )
        return True

    # --- ВСТАВИТЬ ЭТОТ МЕТОД В КЛАСС AgentMemory (например, перед get_profile_str) ---
    async def get_last_conversation_summary(self) -> str:
        """Получает последнее сжатое резюме диалога."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            stmt = (
                select(UserFact)
                .filter_by(category="conversation_summary")
                .order_by(UserFact.id.desc())
                .limit(1)
            )
            result = await s.execute(stmt)
            fact = result.scalars().first()
            if fact:
                return f"🗂 **РАНЕЕ В ДИАЛОГЕ**:\n{fact.fact_text}"
            return ""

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
            updates = {}
            
            # Поиск роста (например: "Рост 183", "height 183cm")
            height_match = re.search(r'(?:рост|height)[\s:-]*(\d{2,3})', text, re.IGNORECASE)
            if height_match:
                updates['height'] = int(height_match.group(1))

            # Поиск веса (например: "Вес 66", "weight 66.5 kg")
            weight_match = re.search(r'(?:вес|weight)[\s:-]*(\d{2,3}(?:[.,]\d)?)', text, re.IGNORECASE)
            if weight_match:
                updates['weight'] = float(weight_match.group(1).replace(',', '.'))

            if updates:
                await self.update_profile(updates)
                logger.info(f"🔄 Auto-synced profile from fact: {updates}")
                
        except Exception as e:
            logger.warning(f"Failed to sync profile from text: {e}")

    async def save_fact(self, text: str, category: str = "general"):
        """Сохраняет факт о пользователе."""
        await self._ensure_initialized()
        if not text: return
        
        # 1. Пытаемся синхронизировать профиль, если факт содержит биометрию
        await self._sync_profile_from_text(text)  # <--- ВСТАВИТЬ ВЫЗОВ ЗДЕСЬ

        if category in ["planning_temp", "strategy_tactics", "planning_context"]:
            enriched_text = text
        else:
            enriched_text = self._extract_tags(text)
            
        vec = await self._get_embedding(enriched_text)
        
        async with self.async_session() as s:
            stmt = select(UserFact).filter(UserFact.fact_text == enriched_text)
            result = await s.execute(stmt)
            
            if not result.scalars().first():
                new_fact = UserFact(
                    fact_text=enriched_text, 
                    category=category, 
                    embedding_json=json.dumps(vec) if vec else None
                )
                s.add(new_fact)
                await s.flush()
                
                if self.chroma_collection and vec:
                    try:
                        self.chroma_collection.add(
                            ids=[str(new_fact.id)],
                            embeddings=[vec],
                            documents=[enriched_text],
                            metadatas=[{"category": category}]
                        )
                    except Exception as e:
                        logger.warning("Ошибка синхронизации с ChromaDB", error=str(e))
                
                await s.commit()

    # --- ПРОФИЛЬ ---
    async def get_profile_data(self) -> dict:
        """Получает данные профиля."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(UserProfile))
            p = result.scalars().first()
            return {"height": p.height, "weight": p.weight} if p else {"height": 0, "weight": 0}

    async def get_profile_str(self) -> str:
        """Получает строковое представление профиля."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(UserProfile))
            p = result.scalars().first()
            
            if not p:
                return "👤 **Профиль** (не заполнен)"
            
            stmt = select(UserFact).filter(
                UserFact.fact_text.like("%#health_issue%"),
                UserFact.category.notin_(['planning_temp', 'strategy_tactics', 'planning_context', 'conversation_summary'])
            ).order_by(UserFact.id.desc()).limit(2)
            result = await s.execute(stmt)
            health_issues = result.scalars().all()
            
            stmt = select(UserFact).filter(
                UserFact.category.notin_(['planning_temp', 'strategy_tactics', 'planning_context', 'conversation_summary'])
            ).order_by(UserFact.id.desc()).limit(5)
            result = await s.execute(stmt)
            recent_facts = result.scalars().all()
            
            issues_str = ""
            if health_issues:
                issues_str = "\n🚑 **АКТИВНЫЕ ПРОБЛЕМЫ**:\n" + "\n".join([f"- {f.fact_text}" for f in health_issues])

            fact_list = [f"- {f.fact_text}" for f in recent_facts]
            return f"👤 **Профиль** (Рост {p.height} см, Вес {p.weight} кг){issues_str}\n🧠 **Последние факты**:\n" + "\n".join(fact_list)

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
        
        if self.chroma_collection:
            return await self._search_with_chromadb(query_vec, limit, category_filter, min_score)
        
        return await self._search_with_numpy(query_vec, limit, category_filter, min_score)
    
    async def _search_with_chromadb(
        self, 
        query_vec: List[float], 
        limit: int,
        category_filter: Optional[str],
        min_score: float
    ) -> str:
        """Векторный поиск через ChromaDB."""
        try:
            where_filter = None
            if category_filter:
                where_filter = {"category": category_filter}
            
            results = self.chroma_collection.query(
                query_embeddings=[query_vec],
                n_results=limit,
                where=where_filter,
                include=["documents", "distances"]
            )
            
            if not results['documents'] or not results['documents'][0]:
                return "Нет релевантных фактов."
            
            facts = []
            for doc, dist in zip(results['documents'][0], results['distances'][0]):
                similarity = 1 - dist
                if similarity >= min_score:
                    facts.append(doc)
            
            if not facts:
                return "Нет релевантных фактов."
            
            return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in facts])
            
        except Exception as e:
            logger.warning("Ошибка поиска в ChromaDB, fallback на numpy", error=str(e))
            return await self._search_with_numpy(query_vec, limit, category_filter, min_score)
    
    async def _search_with_numpy(
        self, 
        query_vec: List[float], 
        limit: int,
        category_filter: Optional[str],
        min_score: float
    ) -> str:
        """Векторный поиск через numpy."""
        async with self.async_session() as s:
            stmt = select(UserFact).filter(
                UserFact.embedding_json.isnot(None),
                UserFact.category != 'planning_temp'
            )
            
            if category_filter:
                stmt = stmt.filter(UserFact.category == category_filter)
            
            result = await s.execute(stmt)
            all_facts = result.scalars().all()
            
            if not all_facts:
                return "Нет релевантных фактов."
            
            vectors = [json.loads(f.embedding_json) for f in all_facts]
            similarities = self._batch_cosine_similarity(query_vec, vectors)
            
            results_list = []
            for i, score in enumerate(similarities):
                if score >= min_score:
                    results_list.append((float(score), all_facts[i].fact_text))
            
            results_list.sort(key=lambda x: x[0], reverse=True)
            top_facts = [r[1] for r in results_list[:limit]]
            
            if not top_facts:
                return "Нет релевантных фактов."
            
            return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in top_facts])

    async def update_profile(self, updates: dict):
        """Обновляет профиль пользователя."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(UserProfile))
            p = result.scalars().first()
            if not p:
                return
            
            if 'height' in updates:
                p.height = updates['height']
            if 'weight' in updates:
                p.weight = updates['weight']
            if 'equipment' in updates:
                p.equipment = updates['equipment']
            
            # Логика обновления JSON preferences
            current_prefs = json.loads(p.preferences) if p.preferences else {}
            
            if 'preference_key' in updates:
                key = updates['preference_key']
                val = updates['preference_val']
                current_prefs[key] = val
                p.preferences = json.dumps(current_prefs, ensure_ascii=False)
            
            await s.commit()

    # --- ДОБАВИТЬ ЭТОТ МЕТОД ---
    async def get_preference(self, key: str, default: Any = None) -> Any:
        """Получает значение конкретной настройки из профиля."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(UserProfile))
            p = result.scalars().first()
            if not p or not p.preferences:
                return default
            
            try:
                prefs = json.loads(p.preferences)
                return prefs.get(key, default)
            except:
                return default

    async def get_all_facts_with_ids(self, limit=50) -> str:
        """Получает все факты с ID."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            stmt = select(UserFact).order_by(UserFact.id.desc()).limit(limit)
            result = await s.execute(stmt)
            facts = result.scalars().all()
            
            if not facts:
                return "📭 База фактов пуста."
            report = "🧠 **Сохраненные факты**:\n"
            for f in facts:
                report += f"[ID: {f.id}] ({f.category}) {f.fact_text}\n"
            return report

    async def delete_fact(self, fact_id: int) -> str:
        """Удаляет факт по ID."""
        await self._ensure_initialized()
        async with self.async_session() as s:
            result = await s.execute(select(UserFact).filter_by(id=fact_id))
            fact = result.scalars().first()
            if fact:
                deleted_text = fact.fact_text
                await s.delete(fact)
                await s.flush()
                
                if self.chroma_collection:
                    try:
                        self.chroma_collection.delete(ids=[str(fact_id)])
                    except Exception as e:
                        logger.warning("Ошибка удаления из ChromaDB", fact_id=fact_id, error=str(e))
                
                await s.commit()
                return f"🗑 Факт удален: '{deleted_text}'"
            else:
                return f"⚠️ Факт с ID {fact_id} не найден."

    async def edit_fact(self, fact_id: int, new_text: str) -> str:
        """Редактирует факт."""
        await self._ensure_initialized()
        vec = await self._get_embedding(new_text)
        
        async with self.async_session() as s:
            result = await s.execute(select(UserFact).filter_by(id=fact_id))
            fact = result.scalars().first()
            if fact:
                old_text = fact.fact_text
                fact.fact_text = new_text
                fact.embedding_json = json.dumps(vec) if vec else None
                await s.flush()
                
                if self.chroma_collection and vec:
                    try:
                        self.chroma_collection.update(
                            ids=[str(fact_id)],
                            embeddings=[vec],
                            documents=[new_text],
                            metadatas=[{"category": fact.category or "general"}]
                        )
                    except Exception as e:
                        logger.warning("Ошибка обновления в ChromaDB", fact_id=fact_id, error=str(e))
                
                await s.commit()
                return f"✏️ Факт обновлен.\nБыло: {old_text}\nСтало: {new_text}"
            else:
                return f"⚠️ Факт с ID {fact_id} не найден."

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> str:
        """Удаляет факты по теме."""
        await self._ensure_initialized()
        query_vec = await self._get_embedding(topic)
        if not query_vec: 
            return "⚠️ Ошибка генерации вектора."
        
        async with self.async_session() as s:
            stmt = select(UserFact).filter(
                UserFact.embedding_json.isnot(None),
                UserFact.category != 'planning_temp'
            )
            result = await s.execute(stmt)
            all_facts = result.scalars().all()
            
            if not all_facts:
                return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."
            
            vectors = [json.loads(f.embedding_json) for f in all_facts]
            similarities = self._batch_cosine_similarity(query_vec, vectors)
            
            deleted_ids = []
            deleted_count = 0
            
            for i, score in enumerate(similarities):
                if score > threshold:
                    deleted_ids.append(str(all_facts[i].id))
                    await s.delete(all_facts[i])
                    deleted_count += 1
            
            await s.flush()
            
            if self.chroma_collection and deleted_ids:
                try:
                    self.chroma_collection.delete(ids=deleted_ids)
                except Exception as e:
                    logger.warning("Ошибка пакетного удаления из ChromaDB", ids_count=len(deleted_ids), error=str(e))
            
            await s.commit()
            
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
        async with self.async_session() as s:
            # Экранируем спецсимволы LIKE (%, _, \) для предотвращения 
            # непредусмотренного поведения при пользовательском вводе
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
