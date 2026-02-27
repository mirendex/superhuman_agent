from datetime import datetime, timezone

from sqlalchemy import Column, Integer, String, Text, DateTime, Float, JSON, Boolean, func
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class UserProfile(Base):
    __tablename__ = "user_profile"
    id = Column(Integer, primary_key=True)
    height = Column(Integer, default=0)
    weight = Column(Float, default=0.0)
    equipment = Column(Text, default="[]")
    preferences = Column(JSON, default=dict)


class UserFact(Base):
    __tablename__ = "user_facts"
    id = Column(Integer, primary_key=True)
    category = Column(String)
    fact_text = Column(String)
    embedding_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class StrategicGoal(Base):
    __tablename__ = "strategic_goals"
    id = Column(Integer, primary_key=True)
    goal_name = Column(String)
    status = Column(String, default="active")
    roadmap_json = Column(JSON)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class WeeklyReviewLog(Base):
    __tablename__ = "weekly_reviews"
    id = Column(Integer, primary_key=True)
    week_start_date = Column(String)
    week_end_date = Column(String)
    focus_area = Column(String)
    completion_percentage = Column(Integer)
    summary_text = Column(Text)
    key_wins = Column(Text)
    blockers = Column(Text)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class ChatMessage(Base):
    __tablename__ = "chat_history"
    id = Column(Integer, primary_key=True)
    role = Column(String)
    content_json = Column(Text)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class SystemState(Base):
    __tablename__ = "system_state"
    key = Column(String, primary_key=True)
    value = Column(String)


class PendingNutritionLog(Base):
    """Temporary storage for nutrition data between photo upload and confirmation."""

    __tablename__ = "pending_nutrition_logs"
    user_id = Column(Integer, primary_key=True)
    nutrition_data_json = Column(JSON)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class PendingAction(Base):
    """Stores pending draft actions that require user confirmation."""

    __tablename__ = "pending_actions"
    id = Column(Integer, primary_key=True)
    user_id = Column(String)
    batch_id = Column(String, nullable=True)
    tool_name = Column(String)
    tool_args_json = Column(Text)
    preview_text = Column(Text)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class AgentCheckIn(Base):
    """Agent self-activation schedule."""

    __tablename__ = "agent_checkins"

    id = Column(Integer, primary_key=True)
    cron_schedule = Column(String)
    context = Column(Text)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class DailyEnergyState(Base):
    """Daily snapshot of energy / burnout indicators."""

    __tablename__ = "daily_energy_states"

    date = Column(String, primary_key=True)           # YYYY-MM-DD
    base_score = Column(Integer, default=0)            # computed energy score 0-100
    schedule_drain = Column(Integer, default=0)        # calendar load penalty
    hrv_rmssd = Column(Float, nullable=True)           # HRV RMSSD (ms)
    resting_hr = Column(Float, nullable=True)          # resting heart rate (bpm)
    subjective_feel = Column(Integer, nullable=True)   # user self-rating 1-10
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class GoogleIntegration(Base):
    __tablename__ = "google_integrations"
    user_id = Column(String, primary_key=True)
    token_json = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
