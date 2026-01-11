import json
import os
import numpy as np
from datetime import datetime
from typing import List, Optional, Dict, Any
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Float
from sqlalchemy.orm import declarative_base, sessionmaker
from openai import AsyncOpenAI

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
    def __init__(self, db_path="lifeos.db"):
        self.engine = create_engine(f'sqlite:///{db_path}')
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self._init_defaults()
        self.UserProfile_cls = UserProfile 
        
        self.embedding_client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1"
        )

    def _init_defaults(self):
        s = self.Session()
        if not s.query(UserProfile).first():
            s.add(UserProfile())
        if not s.query(SystemState).filter_by(key="planning_phase").first():
            s.add(SystemState(key="planning_phase", value="IDLE"))
        s.commit()
        s.close()

    # --- VECTOR UTILS ---
    async def _get_embedding(self, text: str) -> List[float]:
        if not text: return []
        try:
            resp = await self.embedding_client.embeddings.create(input=text, model="text-embedding-3-small")
            return resp.data[0].embedding
        except Exception as e:
            print(f"⚠️ Embedding Error: {e}")
            return []

    def _cosine_similarity(self, vec_a, vec_b):
        return np.dot(vec_a, vec_b) / (np.linalg.norm(vec_a) * np.linalg.norm(vec_b))

    # --- STATE MANAGEMENT ---
    def set_planning_phase(self, phase: str):
        s = self.Session()
        state = s.query(SystemState).filter_by(key="planning_phase").first()
        if state: state.value = phase
        else: s.add(SystemState(key="planning_phase", value=phase))
        s.commit()
        s.close()

    def get_planning_phase(self) -> str:
        s = self.Session()
        state = s.query(SystemState).filter_by(key="planning_phase").first()
        val = state.value if state else "IDLE"
        s.close()
        return val

    # --- HISTORY ---
    def add_message(self, message: Dict[str, Any]):
        s = self.Session()
        s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False)))
        s.commit()
        s.close()
        
    def get_recent_history(self, limit=20) -> List[Dict]:
        s = self.Session()
        msgs = s.query(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit).all()
        s.close()
        return [json.loads(m.content_json) for m in reversed(msgs)]
    
    def clear_history(self):
        s = self.Session()
        s.query(ChatMessage).delete()
        state = s.query(SystemState).filter_by(key="planning_phase").first()
        if state: state.value = "IDLE"
        s.commit()
        s.close()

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
        # чтобы не ломать JSON структуру (избегаем ошибки "Extra data").
        if category == "planning_temp":
            enriched_text = text
        else:
            enriched_text = self._extract_tags(text)
            
        vec = await self._get_embedding(enriched_text)
        s = self.Session()
        # Простая проверка на дубликаты
        if not s.query(UserFact).filter(UserFact.fact_text == enriched_text).first():
            s.add(UserFact(fact_text=enriched_text, category=category, embedding_json=json.dumps(vec) if vec else None))
            s.commit()
        s.close()

    # --- ПРОФИЛЬ ---
    def get_profile_data(self) -> dict:
        s = self.Session()
        p = s.query(UserProfile).first()
        data = {"height": p.height, "weight": p.weight}
        s.close()
        return data

    def get_profile_str(self) -> str:
        s = self.Session()
        p = s.query(UserProfile).first()
        health_issues = s.query(UserFact).filter(UserFact.fact_text.like("%#health_issue%")).order_by(UserFact.id.desc()).limit(2).all()
        recent_facts = s.query(UserFact).order_by(UserFact.id.desc()).limit(5).all()
        s.close()
        
        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **АКТИВНЫЕ ПРОБЛЕМЫ**:\n" + "\n".join([f"- {f.fact_text}" for f in health_issues])

        fact_list = [f"- {f.fact_text}" for f in recent_facts]
        return f"👤 **Профиль** (Рост {p.height} см, Вес {p.weight} кг){issues_str}\n🧠 **Последние факты**:\n" + "\n".join(fact_list)

    async def search_relevant_facts(self, query: str, limit=5) -> str:
        query_vec = await self._get_embedding(query)
        if not query_vec: return ""
        s = self.Session()
        all_facts = s.query(UserFact).filter(UserFact.embedding_json.isnot(None)).all()
        s.close()
        results = []
        for f in all_facts:
            f_vec = json.loads(f.embedding_json)
            score = self._cosine_similarity(query_vec, f_vec)
            results.append((score, f.fact_text))
        results.sort(key=lambda x: x[0], reverse=True)
        top_facts = [r[1] for r in results[:limit]]
        if not top_facts: return "Нет релевантных фактов."
        return "🧠 **Память (найдено по смыслу)**:\n" + "\n".join([f"- {t}" for t in top_facts])

    def update_profile(self, updates: dict):
        s = self.Session()
        p = s.query(UserProfile).first()
        if 'height' in updates: p.height = updates['height']
        if 'weight' in updates: p.weight = updates['weight']
        if 'equipment' in updates: p.equipment = updates['equipment']
        current_prefs = json.loads(p.preferences)
        if 'preference_key' in updates:
            current_prefs[updates['preference_key']] = updates['preference_val']
        p.preferences = json.dumps(current_prefs)
        s.commit()
        s.close()

    def get_all_facts_with_ids(self, limit=50) -> str:
        s = self.Session()
        facts = s.query(UserFact).order_by(UserFact.id.desc()).limit(limit).all()
        s.close()
        if not facts: return "📭 База фактов пуста."
        report = "🧠 **Сохраненные факты**:\n"
        for f in facts: report += f"[ID: {f.id}] ({f.category}) {f.fact_text}\n"
        return report

    def delete_fact(self, fact_id: int) -> str:
        s = self.Session()
        fact = s.query(UserFact).filter_by(id=fact_id).first()
        if fact:
            deleted_text = fact.fact_text
            s.delete(fact)
            s.commit()
            msg = f"🗑 Факт удален: '{deleted_text}'"
        else:
            msg = f"⚠️ Факт с ID {fact_id} не найден."
        s.close()
        return msg

    async def edit_fact(self, fact_id: int, new_text: str) -> str:
        s = self.Session()
        fact = s.query(UserFact).filter_by(id=fact_id).first()
        if fact:
            old_text = fact.fact_text
            fact.fact_text = new_text
            vec = await self._get_embedding(new_text)
            fact.embedding_json = json.dumps(vec) if vec else None
            s.commit()
            msg = f"✏️ Факт обновлен.\nБыло: {old_text}\nСтало: {new_text}"
        else:
            msg = f"⚠️ Факт с ID {fact_id} не найден."
        s.close()
        return msg

    async def delete_facts_by_topic(self, topic: str, threshold: float = 0.85) -> str:
        query_vec = await self._get_embedding(topic)
        if not query_vec: return "⚠️ Ошибка генерации вектора."
        s = self.Session()
        all_facts = s.query(UserFact).filter(UserFact.embedding_json.isnot(None)).all()
        deleted_count = 0
        deleted_texts = []
        for f in all_facts:
            f_vec = json.loads(f.embedding_json)
            score = self._cosine_similarity(query_vec, f_vec)
            if score > threshold:
                deleted_texts.append(f"[ID {f.id}] {f.fact_text}")
                s.delete(f)
                deleted_count += 1
        s.commit()
        s.close()
        if deleted_count == 0: return f"🤷‍♂️ Фактов по теме '{topic}' не найдено."
        return f"🗑 Удалено {deleted_count} фактов по теме '{topic}'."

    def _clean_planning_artifacts(self) -> int:
        s = self.Session()
        artifacts = s.query(UserFact).filter(
            (UserFact.category == 'planning_temp') | 
            (UserFact.fact_text.like("TEMP_HIERARCHY%")) | 
            (UserFact.fact_text.like("TEMP_ROADMAP%"))
        ).all()
        count = len(artifacts)
        for art in artifacts: s.delete(art)
        s.commit()
        s.close()
        return count

    # --- GOALS ---
    def save_goal(self, name: str, roadmap: dict):
        s = self.Session()
        existing = s.query(StrategicGoal).filter_by(goal_name=name, status="active").first()
        if existing:
            existing.roadmap_json = json.dumps(roadmap, ensure_ascii=False)
        else:
            s.add(StrategicGoal(goal_name=name, status="active", roadmap_json=json.dumps(roadmap, ensure_ascii=False)))
        s.commit()
        s.close()

    def update_active_goal_roadmap(self, new_roadmap: dict) -> bool:
        s = self.Session()
        name = new_roadmap.get('goal_name')
        if name:
            goal = s.query(StrategicGoal).filter_by(goal_name=name, status="active").first()
        else:
            goal = s.query(StrategicGoal).filter_by(status="active").first()
            
        success = False
        if goal:
            goal.roadmap_json = json.dumps(new_roadmap, ensure_ascii=False)
            if 'goal_name' in new_roadmap:
                goal.goal_name = new_roadmap['goal_name']
            s.commit()
            success = True
        s.close()
        return success

    def get_active_goal_json(self) -> Optional[dict]:
        s = self.Session()
        goal = s.query(StrategicGoal).filter_by(status="active").first()
        s.close()
        if not goal: return None
        try: return json.loads(goal.roadmap_json)
        except: return None

    def get_active_goals_context(self) -> str:
        s = self.Session()
        goals = s.query(StrategicGoal).filter_by(status="active").all()
        s.close()
        
        if not goals: return "Нет активных стратегических целей."
        
        report = "🎯 **АКТИВНЫЕ СТРАТЕГИИ**:\n"
        for g in goals:
            try:
                rmap = json.loads(g.roadmap_json)
                phases = rmap.get('phases', [])
                current_phase = phases[0]['phase_name'] if phases else 'Start'
                report += f"🔹 **{g.goal_name}** (Этап: {current_phase})\n"
            except:
                report += f"🔹 **{g.goal_name}**\n"
        
        return report

    # --- REVIEWS ---
    def save_weekly_review(self, start, end, focus, percent, summary, wins, blockers):
        s = self.Session()
        s.add(WeeklyReviewLog(week_start_date=start, week_end_date=end, focus_area=focus, completion_percentage=percent, summary_text=summary, key_wins=wins, blockers=blockers))
        s.commit()
        s.close()

    def get_month_reviews(self) -> str:
        s = self.Session()
        reviews = s.query(WeeklyReviewLog).order_by(WeeklyReviewLog.id.desc()).limit(4).all()
        s.close()
        if not reviews: return "Нет данных за месяц."
        report = ""
        for r in reversed(reviews):
            report += f"Week ({r.week_start_date}): {r.completion_percentage}% done. Wins: {r.key_wins}. Issues: {r.blockers}\n"
        return report