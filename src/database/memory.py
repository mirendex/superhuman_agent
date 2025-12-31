import json
from datetime import datetime
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()

class TaskLog(Base):
    __tablename__ = 'task_logs'
    id = Column(Integer, primary_key=True)
    task_name = Column(String)
    category = Column(String)
    planned_minutes = Column(Integer)
    actual_minutes = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)

class ChatMessage(Base):
    __tablename__ = 'chat_history'
    id = Column(Integer, primary_key=True)
    role = Column(String)
    content_json = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)

# --- НОВАЯ ТАБЛИЦА: Долгосрочные цели ---
class StrategicGoal(Base):
    __tablename__ = 'strategic_goals'
    id = Column(Integer, primary_key=True)
    goal_name = Column(String)       # "Английский B2"
    status = Column(String)          # active, completed, on_hold
    roadmap_json = Column(Text)      # Весь план по месяцам (JSON)
    created_at = Column(DateTime, default=datetime.utcnow)

class AgentMemory:
    def __init__(self, db_path="lifeos.db"):
        self.engine = create_engine(f'sqlite:///{db_path}')
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)

    # ... (старые методы log_task, add_message остаются без изменений) ...
    def log_task(self, name, category, planned, actual=None):
        s = self.Session(); s.add(TaskLog(task_name=name, category=category, planned_minutes=planned, actual_minutes=actual or planned)); s.commit(); s.close()
    
    def get_adaptive_duration(self, category, default):
        s = self.Session(); logs = s.query(TaskLog).filter_by(category=category).limit(20).all(); s.close()
        if len(logs) < 3: return default
        return max(15, int(round((sum(l.actual_minutes for l in logs)/len(logs))/5.0)*5))

    def add_message(self, message):
        s = self.Session(); s.add(ChatMessage(role=message.get("role"), content_json=json.dumps(message, ensure_ascii=False))); s.commit(); s.close()
        
    def get_recent_history(self, limit=15):
        s = self.Session(); msgs = s.query(ChatMessage).order_by(ChatMessage.id.desc()).limit(limit).all(); s.close()
        return [json.loads(m.content_json) for m in reversed(msgs)]
    
    def clear_history(self):
        s = self.Session(); s.query(ChatMessage).delete(); s.commit(); s.close()

    # --- НОВЫЕ МЕТОДЫ ДЛЯ СТРАТЕГИИ ---
    def save_goal(self, name: str, roadmap: dict):
        """Сохраняет долгосрочную цель и план."""
        session = self.Session()
        # Если цель с таким именем есть - обновляем
        existing = session.query(StrategicGoal).filter_by(goal_name=name).first()
        if existing:
            existing.roadmap_json = json.dumps(roadmap, ensure_ascii=False)
            existing.status = "active"
        else:
            new_goal = StrategicGoal(
                goal_name=name,
                status="active",
                roadmap_json=json.dumps(roadmap, ensure_ascii=False)
            )
            session.add(new_goal)
        session.commit()
        session.close()

    def get_active_goals(self):
        """Возвращает список активных целей."""
        session = self.Session()
        goals = session.query(StrategicGoal).filter_by(status="active").all()
        session.close()
        
        result = []
        for g in goals:
            try:
                roadmap = json.loads(g.roadmap_json)
                result.append({"id": g.id, "name": g.goal_name, "roadmap": roadmap})
            except:
                continue
        return result