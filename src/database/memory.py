import json
import os
import numpy as np
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple, Generator
from functools import lru_cache
from contextlib import contextmanager
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Float
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from openai import AsyncOpenAI

# Подсчёт токенов для управления контекстом
try:
    import tiktoken
    TIKTOKEN_AVAILABLE = True
except ImportError:
    TIKTOKEN_AVAILABLE = False
    print("ℹ️ tiktoken не установлен. Используется приблизительный подсчёт токенов.")


# Кэшированный encoder на уровне модуля (загружается один раз)
@lru_cache(maxsize=1)
def _get_tiktoken_encoder():
    """Возвращает кэшированный tiktoken encoder (cl100k_base для GPT-4/Gemini)."""
    if TIKTOKEN_AVAILABLE:
        # cl100k_base хорошо работает для большинства современных моделей
        return tiktoken.get_encoding("cl100k_base")
    return None


# Опциональная поддержка ChromaDB для масштабируемого векторного поиска
try:
    import chromadb
    from chromadb.config import Settings
    CHROMADB_AVAILABLE = True
except ImportError:
    CHROMADB_AVAILABLE = False
    print("ℹ️ ChromaDB не установлен. Используется SQLite + numpy для векторного поиска.")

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

# ==========================================
# МЕНЕДЖЕР ПАМЯТИ
# ==========================================

class AgentMemory:
    """
    Менеджер памяти с поддержкой векторного поиска.
    
    Использует ChromaDB если установлен (рекомендуется для 500+ фактов),
    иначе fallback на оптимизированный numpy поиск.
    """
    
    # Категории для предварительной фильтрации
    SEARCH_CATEGORIES = {
        'health': ['health', 'fitness', 'medical'],
        'work': ['work', 'project', 'career'],
        'goals': ['goals', 'planning', 'strategy'],
        'general': ['general', 'preferences']
    }
    
    def __init__(self, db_path="lifeos.db", use_chroma: bool = True):
        self.engine = create_engine(f'sqlite:///{db_path}')
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self._init_defaults()
        self.UserProfile_cls = UserProfile 
        
        self.embedding_client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1"
        )
        
        # Инициализация ChromaDB (если доступен и включен)
        self.chroma_client = None
        self.chroma_collection = None
        if CHROMADB_AVAILABLE and use_chroma:
            self._init_chromadb(db_path)
        
        # Кэш для недавних векторных запросов
        self._embedding_cache: Dict[str, List[float]] = {}
        self._cache_max_size = 100
    
    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        """
        Контекстный менеджер для безопасной работы с сессией SQLAlchemy.
        
        Автоматически выполняет commit при успешном завершении,
        rollback при ошибке, и всегда закрывает сессию.
        
        Использование:
            with self.session_scope() as session:
                user = session.query(User).first()
                # commit и close произойдут автоматически
        """
        session = self.Session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    
    def _init_chromadb(self, db_path: str):
        """Инициализирует ChromaDB для векторного поиска."""
        try:
            chroma_path = db_path.replace('.db', '_chroma')
            self.chroma_client = chromadb.PersistentClient(
                path=chroma_path,
                settings=Settings(anonymized_telemetry=False)
            )
            self.chroma_collection = self.chroma_client.get_or_create_collection(
                name="user_facts",
                metadata={"hnsw:space": "cosine"}  # Используем косинусное расстояние
            )
            print(f"✅ ChromaDB инициализирован: {chroma_path}")
            
            # Синхронизируем существующие факты из SQLite в ChromaDB
            self._sync_to_chromadb()
        except Exception as e:
            print(f"⚠️ Ошибка инициализации ChromaDB: {e}")
            self.chroma_client = None
            self.chroma_collection = None
    
    def _sync_to_chromadb(self):
        """Синхронизирует факты из SQLite в ChromaDB (при первом запуске)."""
        if not self.chroma_collection:
            return
        
        with self.session_scope() as s:
            facts = s.query(UserFact).filter(UserFact.embedding_json.isnot(None)).all()
            
            if not facts:
                return
                
            # Проверяем, какие ID уже есть в ChromaDB
            existing_ids = set()
            try:
                result = self.chroma_collection.get()
                existing_ids = set(result['ids']) if result['ids'] else set()
            except:
                pass
            
            # Добавляем только новые
            new_facts = [f for f in facts if str(f.id) not in existing_ids]
            if new_facts:
                ids = [str(f.id) for f in new_facts]
                embeddings = [json.loads(f.embedding_json) for f in new_facts]
                documents = [f.fact_text for f in new_facts]
                metadatas = [{"category": f.category or "general"} for f in new_facts]
                
                self.chroma_collection.add(
                    ids=ids,
                    embeddings=embeddings,
                    documents=documents,
                    metadatas=metadatas
                )
                print(f"📥 Синхронизировано {len(new_facts)} фактов в ChromaDB")

    def _init_defaults(self):
        with self.session_scope() as s:
            if not s.query(UserProfile).first():
                s.add(UserProfile())
            if not s.query(SystemState).filter_by(key="planning_phase").first():
                s.add(SystemState(key="planning_phase", value="IDLE"))

    # --- VECTOR UTILS ---
    async def _get_embedding(self, text: str, use_cache: bool = True) -> List[float]:
        """
        Получает эмбеддинг текста с кэшированием.
        """
        if not text: 
            return []
        
        # Проверяем кэш
        cache_key = text[:200]  # Ключ = первые 200 символов
        if use_cache and cache_key in self._embedding_cache:
            return self._embedding_cache[cache_key]
        
        try:
            resp = await self.embedding_client.embeddings.create(
                input=text, 
                model="text-embedding-3-small"
            )
            embedding = resp.data[0].embedding
            
            # Сохраняем в кэш
            if use_cache:
                if len(self._embedding_cache) >= self._cache_max_size:
                    # Удаляем самый старый элемент (FIFO)
                    oldest_key = next(iter(self._embedding_cache))
                    del self._embedding_cache[oldest_key]
                self._embedding_cache[cache_key] = embedding
            
            return embedding
        except Exception as e:
            print(f"⚠️ Embedding Error: {e}")
            return []

    def _cosine_similarity(self, vec_a: List[float], vec_b: List[float]) -> float:
        """Вычисляет косинусное сходство между двумя векторами."""
        a = np.array(vec_a)
        b = np.array(vec_b)
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
    
    def _batch_cosine_similarity(self, query_vec: List[float], vectors: List[List[float]]) -> np.ndarray:
        """
        Батчевое вычисление косинусного сходства (оптимизировано для numpy).
        Значительно быстрее чем цикл при большом количестве векторов.
        """
        if not vectors:
            return np.array([])
        
        query = np.array(query_vec)
        matrix = np.array(vectors)
        
        # Нормализуем все векторы за одну операцию
        query_norm = query / np.linalg.norm(query)
        matrix_norms = matrix / np.linalg.norm(matrix, axis=1, keepdims=True)
        
        # Скалярное произведение всех векторов с запросом
        similarities = np.dot(matrix_norms, query_norm)
        
        return similarities

    # --- STATE MANAGEMENT ---
    def set_planning_phase(self, phase: str):
        with self.session_scope() as s:
            state = s.query(SystemState).filter_by(key="planning_phase").first()
            if state:
                state.value = phase
            else:
                s.add(SystemState(key="planning_phase", value=phase))

    def get_planning_phase(self) -> str:
        with self.session_scope() as s:
            state = s.query(SystemState).filter_by(key="planning_phase").first()
            return state.value if state else "IDLE"

    # --- HISTORY ---
    def add_message(self, message: Dict[str, Any]):
        """Сохраняет сообщение с меткой времени для контекста диалога."""
        # Добавляем timestamp если его нет
        if 'timestamp' not in message:
            import pendulum
            message['timestamp'] = pendulum.now().to_iso8601_string()
        
        with self.session_scope() as s:
            s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False)))
        
    def get_recent_history(self, limit=20) -> List[Dict]:
        """Возвращает историю с временными метками для понимания контекста."""
        import pendulum
        
        with self.session_scope() as s:
            msgs = s.query(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit).all()
            result = []
            
            for m in reversed(msgs):
                try:
                    data = json.loads(m.content_json)
                    
                    # Добавляем читаемую метку времени если есть timestamp
                    if 'timestamp' in data:
                        try:
                            dt = pendulum.parse(data['timestamp'])
                            # Форматируем относительно текущего времени
                            now = pendulum.now()
                            if dt.is_same_day(now):
                                time_label = f"[Сегодня {dt.format('HH:mm')}]"
                            elif dt.is_same_day(now.subtract(days=1)):
                                time_label = f"[Вчера {dt.format('HH:mm')}]"
                            else:
                                time_label = f"[{dt.format('DD.MM HH:mm')}]"
                            
                            # Добавляем метку в начало контента для user/assistant
                            if data.get('role') in ('user', 'assistant') and data.get('content'):
                                data['content'] = f"{time_label} {data['content']}"
                        except:
                            pass
                    
                    # Убираем timestamp из итогового сообщения (чтобы не ломать формат)
                    data.pop('timestamp', None)
                    result.append(data)
                except:
                    result.append(json.loads(m.content_json))
            
            return result
    
    def count_tokens(self, text: str) -> int:
        """
        Подсчитывает количество токенов в тексте.
        Использует tiktoken если доступен, иначе приближённый подсчёт.
        """
        if not text:
            return 0
            
        encoder = _get_tiktoken_encoder()
        if encoder:
            return len(encoder.encode(text))
        
        # Fallback: приближённый подсчёт (~3 символа на токен для русского)
        # Для русского текста чуть больше токенов на символ
        return len(text) // 3
    
    def count_history_tokens(self) -> int:
        """
        Подсчитывает общее количество токенов во всей истории сообщений.
        Включает роли и контент для точного подсчёта.
        """
        with self.session_scope() as s:
            messages = s.query(ChatMessage).all()
            
            if not messages:
                return 0
            
            total_tokens = 0
            for msg in messages:
                try:
                    data = json.loads(msg.content_json)
                    # Подсчитываем токены для роли и контента
                    role = data.get('role', '')
                    content = data.get('content', '')
                    
                    # Формат сообщения: ~4 токена на структуру + роль + контент
                    total_tokens += 4  # Структурные токены (role:, content:, etc.)
                    total_tokens += self.count_tokens(role)
                    total_tokens += self.count_tokens(content)
                except (json.JSONDecodeError, AttributeError):
                    # Fallback для некорректных сообщений
                    total_tokens += self.count_tokens(msg.content_json or "")
            
            return total_tokens

    def clear_history(self):
        with self.session_scope() as s:
            s.query(ChatMessage).delete()
            state = s.query(SystemState).filter_by(key="planning_phase").first()
            if state:
                state.value = "IDLE"

    def get_message_count(self) -> int:
        """Возвращает количество сообщений в истории."""
        with self.session_scope() as s:
            return s.query(ChatMessage).count()

    async def compress_history(self, llm_client, model: str, keep_recent: int = 4) -> bool:
        """
        Сжимает историю диалога в краткое резюме (токен-ориентированное).
        
        Алгоритм:
        1. Берет все сообщения кроме последних `keep_recent`
        2. Подсчитывает токены до и после сжатия
        3. Генерирует summary через LLM
        4. Сохраняет summary как факт в категорию 'conversation_summary'
        5. Удаляет старые сообщения
        
        Args:
            llm_client: AsyncOpenAI клиент для генерации summary
            model: Название модели
            keep_recent: Сколько последних сообщений сохранить
            
        Returns:
            True если сжатие выполнено, False если недостаточно сообщений
        """
        tokens_before = self.count_history_tokens()
        
        with self.session_scope() as s:
            total_msgs = s.query(ChatMessage).count()
            
            # Не сжимаем если мало сообщений
            if total_msgs <= keep_recent + 2:
                return False
            
            # Получаем старые сообщения для сжатия
            all_msgs = s.query(ChatMessage).order_by(ChatMessage.id.asc()).all()
            to_compress = all_msgs[:-keep_recent] if keep_recent > 0 else all_msgs
            
            if len(to_compress) < 3:
                return False
            
            # Формируем текст для сжатия и сохраняем ID пока сессия активна
            conversation_text = ""
            ids_to_delete = []
            for msg in to_compress:
                ids_to_delete.append(msg.id)  # Сохраняем ID внутри сессии
                try:
                    data = json.loads(msg.content_json)
                    role = data.get('role', 'unknown')
                    content = data.get('content', '')[:500]  # Обрезаем длинные сообщения
                    conversation_text += f"{role}: {content}\n"
                except:
                    pass
            
            # Ограничиваем входной текст
            if len(conversation_text) > 4000:
                conversation_text = conversation_text[:4000] + "\n...[обрезано]..."
        
        # Генерируем summary через LLM (вне сессии — это async операция)
        try:
            resp = await llm_client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Ты — ассистент для сжатия диалогов. "
                            "Создай КРАТКОЕ резюме (2-4 предложения) ключевых тем, решений и фактов из диалога. "
                            "Фокусируйся на: договоренностях, важных датах, решениях пользователя, выявленных фактах о пользователе. "
                            "НЕ включай приветствия, вежливость, технические детали. "
                            "Пиши от третьего лица: 'Пользователь обсуждал...', 'Было решено...'"
                        )
                    },
                    {"role": "user", "content": f"Сожми этот диалог:\n\n{conversation_text}"}
                ],
                max_tokens=300
            )
            summary = resp.choices[0].message.content.strip()
        except Exception as e:
            print(f"⚠️ History compression LLM error: {e}")
            return False
        
        # Сохраняем summary как факт
        import pendulum
        timestamp = pendulum.now().to_datetime_string()
        await self.save_fact(
            f"[Сводка диалога {timestamp}]: {summary}", 
            category="conversation_summary"
        )
        
        # Удаляем старые сообщения (ids_to_delete уже получены выше)
        with self.session_scope() as s:
            s.query(ChatMessage).filter(ChatMessage.id.in_(ids_to_delete)).delete(synchronize_session=False)
        
        tokens_after = self.count_history_tokens()
        tokens_saved = tokens_before - tokens_after
        
        print(f"📦 История сжата: {len(to_compress)} сообщений → 1 факт | "
              f"Токенов: {tokens_before:,} → {tokens_after:,} (сэкономлено: {tokens_saved:,})")
        return True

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

    async def save_fact(self, text: str, category: str = "general"):
        if not text: return
        
        # 🔥 ИСПРАВЛЕНИЕ: Не добавляем теги к техническим данным планирования,
        # чтобы не ломать JSON структуру и не загрязнять health_issues.
        if category in ["planning_temp", "strategy_tactics", "planning_context"]:
            enriched_text = text
        else:
            enriched_text = self._extract_tags(text)
            
        vec = await self._get_embedding(enriched_text)
        
        with self.session_scope() as s:
            # Простая проверка на дубликаты
            if not s.query(UserFact).filter(UserFact.fact_text == enriched_text).first():
                new_fact = UserFact(
                    fact_text=enriched_text, 
                    category=category, 
                    embedding_json=json.dumps(vec) if vec else None
                )
                s.add(new_fact)
                s.flush()  # Получаем ID до commit
                
                # Синхронизируем с ChromaDB
                if self.chroma_collection and vec:
                    try:
                        self.chroma_collection.add(
                            ids=[str(new_fact.id)],
                            embeddings=[vec],
                            documents=[enriched_text],
                            metadatas=[{"category": category}]
                        )
                    except Exception as e:
                        print(f"⚠️ ChromaDB sync error: {e}")

    # --- ПРОФИЛЬ ---
    def get_profile_data(self) -> dict:
        with self.session_scope() as s:
            p = s.query(UserProfile).first()
            return {"height": p.height, "weight": p.weight}

    def get_profile_str(self) -> str:
        with self.session_scope() as s:
            p = s.query(UserProfile).first()
            
            # 1. Проблемы здоровья (только из категории general/health, не технические)
            health_issues = s.query(UserFact).filter(
                UserFact.fact_text.like("%#health_issue%"),
                UserFact.category.notin_(['planning_temp', 'strategy_tactics', 'planning_context', 'conversation_summary'])
            ).order_by(UserFact.id.desc()).limit(2).all()
            
            # 2. Последние факты (ИСКЛЮЧАЕМ ТЕХНИЧЕСКИЕ КАТЕГОРИИ И СВОДКИ)
            # Фильтруем JSON-ы тактики, черновики и сводки, чтобы не дублировать инфо
            recent_facts = s.query(UserFact).filter(
                UserFact.category.notin_(['planning_temp', 'strategy_tactics', 'planning_context', 'conversation_summary'])
            ).order_by(UserFact.id.desc()).limit(5).all()
            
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
        """
        Поиск релевантных фактов по смыслу.
        
        Args:
            query: Поисковый запрос
            limit: Максимальное количество результатов
            category_filter: Фильтр по категории (health, work, goals, general)
            min_score: Минимальный порог релевантности (0-1)
        
        Returns:
            Отформатированная строка с найденными фактами
        """
        query_vec = await self._get_embedding(query)
        if not query_vec: 
            return ""
        
        # Если ChromaDB доступен — используем его (быстрее для больших объемов)
        if self.chroma_collection:
            return await self._search_with_chromadb(query_vec, limit, category_filter, min_score)
        
        # Fallback на оптимизированный numpy поиск
        return await self._search_with_numpy(query_vec, limit, category_filter, min_score)
    
    async def _search_with_chromadb(
        self, 
        query_vec: List[float], 
        limit: int,
        category_filter: Optional[str],
        min_score: float
    ) -> str:
        """Векторный поиск через ChromaDB (масштабируемый)."""
        try:
            # Формируем фильтр по категории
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
            
            # ChromaDB возвращает distances (меньше = лучше для cosine)
            # Конвертируем в similarity: sim = 1 - distance
            facts = []
            for doc, dist in zip(results['documents'][0], results['distances'][0]):
                similarity = 1 - dist
                if similarity >= min_score:
                    facts.append(doc)
            
            if not facts:
                return "Нет релевантных фактов."
            
            return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in facts])
            
        except Exception as e:
            print(f"⚠️ ChromaDB search error: {e}, falling back to numpy")
            return await self._search_with_numpy(query_vec, limit, category_filter, min_score)
    
    async def _search_with_numpy(
        self, 
        query_vec: List[float], 
        limit: int,
        category_filter: Optional[str],
        min_score: float
    ) -> str:
        """Оптимизированный векторный поиск через numpy (для SQLite)."""
        with self.session_scope() as s:
            # Предварительная фильтрация по категории (снижает нагрузку)
            query = s.query(UserFact).filter(UserFact.embedding_json.isnot(None))
            
            if category_filter:
                query = query.filter(UserFact.category == category_filter)
            
            # Исключаем временные артефакты планирования
            query = query.filter(UserFact.category != 'planning_temp')
            
            all_facts = query.all()
            
            if not all_facts:
                return "Нет релевантных фактов."
            
            # Батчевое вычисление сходства (быстрее чем цикл)
            vectors = [json.loads(f.embedding_json) for f in all_facts]
            similarities = self._batch_cosine_similarity(query_vec, vectors)
            
            # Фильтруем по min_score и сортируем
            results = []
            for i, score in enumerate(similarities):
                if score >= min_score:
                    results.append((float(score), all_facts[i].fact_text))
            
            results.sort(key=lambda x: x[0], reverse=True)
            top_facts = [r[1] for r in results[:limit]]
            
            if not top_facts:
                return "Нет релевантных фактов."
            
            return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in top_facts])

    def update_profile(self, updates: dict):
        with self.session_scope() as s:
            p = s.query(UserProfile).first()
            if 'height' in updates:
                p.height = updates['height']
            if 'weight' in updates:
                p.weight = updates['weight']
            if 'equipment' in updates:
                p.equipment = updates['equipment']
            current_prefs = json.loads(p.preferences)
            if 'preference_key' in updates:
                current_prefs[updates['preference_key']] = updates['preference_val']
            p.preferences = json.dumps(current_prefs)

    def get_all_facts_with_ids(self, limit=50) -> str:
        with self.session_scope() as s:
            facts = s.query(UserFact).order_by(UserFact.id.desc()).limit(limit).all()
            if not facts:
                return "📭 База фактов пуста."
            report = "🧠 **Сохраненные факты**:\n"
            for f in facts:
                report += f"[ID: {f.id}] ({f.category}) {f.fact_text}\n"
            return report

    def delete_fact(self, fact_id: int) -> str:
        with self.session_scope() as s:
            fact = s.query(UserFact).filter_by(id=fact_id).first()
            if fact:
                deleted_text = fact.fact_text
                s.delete(fact)
                s.flush()  # Выполняем до commit
                
                # Синхронизируем с ChromaDB
                if self.chroma_collection:
                    try:
                        self.chroma_collection.delete(ids=[str(fact_id)])
                    except Exception as e:
                        print(f"⚠️ ChromaDB delete error: {e}")
                
                return f"🗑 Факт удален: '{deleted_text}'"
            else:
                return f"⚠️ Факт с ID {fact_id} не найден."

    async def edit_fact(self, fact_id: int, new_text: str) -> str:
        vec = await self._get_embedding(new_text)
        
        with self.session_scope() as s:
            fact = s.query(UserFact).filter_by(id=fact_id).first()
            if fact:
                old_text = fact.fact_text
                fact.fact_text = new_text
                fact.embedding_json = json.dumps(vec) if vec else None
                s.flush()
                
                # Обновляем в ChromaDB
                if self.chroma_collection and vec:
                    try:
                        self.chroma_collection.update(
                            ids=[str(fact_id)],
                            embeddings=[vec],
                            documents=[new_text],
                            metadatas=[{"category": fact.category or "general"}]
                        )
                    except Exception as e:
                        print(f"⚠️ ChromaDB update error: {e}")
                
                return f"✏️ Факт обновлен.\nБыло: {old_text}\nСтало: {new_text}"
            else:
                return f"⚠️ Факт с ID {fact_id} не найден."

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> str:
        query_vec = await self._get_embedding(topic)
        if not query_vec: 
            return "⚠️ Ошибка генерации вектора."
        
        with self.session_scope() as s:
            # Исключаем временные артефакты из удаления
            all_facts = s.query(UserFact).filter(
                UserFact.embedding_json.isnot(None),
                UserFact.category != 'planning_temp'
            ).all()
            
            if not all_facts:
                return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."
            
            # Батчевое вычисление сходства
            vectors = [json.loads(f.embedding_json) for f in all_facts]
            similarities = self._batch_cosine_similarity(query_vec, vectors)
            
            deleted_ids = []
            deleted_count = 0
            
            for i, score in enumerate(similarities):
                if score > threshold:
                    deleted_ids.append(str(all_facts[i].id))
                    s.delete(all_facts[i])
                    deleted_count += 1
            
            s.flush()
            
            # Синхронизируем с ChromaDB
            if self.chroma_collection and deleted_ids:
                try:
                    self.chroma_collection.delete(ids=deleted_ids)
                except Exception as e:
                    print(f"⚠️ ChromaDB batch delete error: {e}")
            
            if deleted_count == 0: 
                return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."
            return f"🗑 Удалено {deleted_count} фактов по теме '{topic}'."

    def _clean_planning_artifacts(self) -> int:
        with self.session_scope() as s:
            artifacts = s.query(UserFact).filter(
                (UserFact.category == 'planning_temp') | 
                (UserFact.fact_text.like("TEMP_HIERARCHY%")) | 
                (UserFact.fact_text.like("TEMP_ROADMAP%"))
            ).all()
            count = len(artifacts)
            for art in artifacts:
                s.delete(art)
            return count

    # --- GOALS ---
    def save_goal(self, name: str, roadmap: dict):
        with self.session_scope() as s:
            existing = s.query(StrategicGoal).filter_by(goal_name=name, status="active").first()
            if existing:
                existing.roadmap_json = json.dumps(roadmap, ensure_ascii=False)
            else:
                s.add(StrategicGoal(goal_name=name, status="active", roadmap_json=json.dumps(roadmap, ensure_ascii=False)))

    def update_active_goal_roadmap(self, new_roadmap: dict) -> bool:
        with self.session_scope() as s:
            name = new_roadmap.get('goal_name')
            if name:
                goal = s.query(StrategicGoal).filter_by(goal_name=name, status="active").first()
            else:
                goal = s.query(StrategicGoal).filter_by(status="active").first()
                
            if goal:
                goal.roadmap_json = json.dumps(new_roadmap, ensure_ascii=False)
                if 'goal_name' in new_roadmap:
                    goal.goal_name = new_roadmap['goal_name']
                return True
            return False

    def get_active_goal_json(self) -> Optional[dict]:
        with self.session_scope() as s:
            goal = s.query(StrategicGoal).filter_by(status="active").first()
            if not goal:
                return None
            try:
                return json.loads(goal.roadmap_json)
            except:
                return None

    def get_active_goals_context(self) -> str:
        """
        Возвращает контекст активных целей.
        Оптимизация: показывает только ТЕКУЩУЮ неделю тактики для экономии токенов.
        """
        import pendulum
        import re
        now = pendulum.now()
        
        with self.session_scope() as s:
            goals = s.query(StrategicGoal).filter_by(status="active").all()
            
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
            
            # 🔥 Ищем актуальную тактику в специальном факте
            tactics_fact = s.query(UserFact).filter(
                UserFact.category == "strategy_tactics"
            ).order_by(UserFact.id.desc()).first()
            
            if tactics_fact:
                try:
                    raw_text = tactics_fact.fact_text.replace("ACTIVE_TACTICS_JSON: ", "")
                    # 🔥 Очистка: убираем теги после JSON (для совместимости со старыми данными)
                    if raw_text.rfind('}') != -1:
                        raw_text = raw_text[:raw_text.rfind('}') + 1]
                    data = json.loads(raw_text)
                    weeks = data.get('weeks', [])
                    month_name = data.get('month_name', 'Текущий месяц')
                    
                    if weeks:
                        report += f"\n⚔️ **ТАКТИКА ({month_name})**:\n"
                        
                        # Определяем текущую неделю по дате
                        current_week_idx = self._find_current_week_index(weeks, now)
                        
                        for i, w in enumerate(weeks):
                            week_dates = w.get('week_dates', f'Неделя {i+1}')
                            week_goal = w.get('week_goal', '')
                            
                            if i == current_week_idx:
                                # Текущая неделя — показываем подробно
                                report += f"📅 **{week_dates}** ← ТЕКУЩАЯ\n"
                                report += f"   🎯 Цель: {week_goal}\n"
                                for task in w.get('key_tasks', []):
                                    report += f"   ▫️ {task}\n"
                            else:
                                # Остальные недели — кратко
                                status = "✅" if i < current_week_idx else "⏳"
                                report += f"{status} {week_dates}: {week_goal}\n"
                        
                except Exception as e:
                    report += f"\n(Ошибка чтения тактики: {e})"
            
            return report
    
    def _find_current_week_index(self, weeks: list, now) -> int:
        """
        Находит индекс текущей недели по датам.
        Парсит форматы: '14.01 - 20.01', '14-20 января', итд.
        Возвращает 0 если не удалось определить.
        """
        import re
        
        current_day = now.day
        current_month = now.month
        
        for i, w in enumerate(weeks):
            week_dates = w.get('week_dates', '')
            
            # Пробуем парсить формат "DD.MM - DD.MM"
            match = re.search(r'(\d{1,2})\.(\d{1,2})\s*[-–]\s*(\d{1,2})\.(\d{1,2})', week_dates)
            if match:
                start_day, start_month = int(match.group(1)), int(match.group(2))
                end_day, end_month = int(match.group(3)), int(match.group(4))
                
                # Проверяем попадание текущей даты в диапазон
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
            
            # Пробуем формат "DD-DD месяц"
            match = re.search(r'(\d{1,2})\s*[-–]\s*(\d{1,2})', week_dates)
            if match:
                start_day, end_day = int(match.group(1)), int(match.group(2))
                if start_day <= current_day <= end_day:
                    return i
        
        # По умолчанию — первая неделя
        return 0

    # --- REVIEWS ---
    def save_weekly_review(self, start, end, focus, percent, summary, wins, blockers):
        with self.session_scope() as s:
            s.add(WeeklyReviewLog(
                week_start_date=start, 
                week_end_date=end, 
                focus_area=focus, 
                completion_percentage=percent, 
                summary_text=summary, 
                key_wins=wins, 
                blockers=blockers
            ))

    def get_month_reviews(self) -> str:
        with self.session_scope() as s:
            reviews = s.query(WeeklyReviewLog).order_by(WeeklyReviewLog.id.desc()).limit(4).all()
            if not reviews:
                return "Нет данных за месяц."
            report = ""
            for r in reversed(reviews):
                report += f"Week ({r.week_start_date}): {r.completion_percentage}% done. Wins: {r.key_wins}. Issues: {r.blockers}\n"
            return report