import os
import json
from typing import List, Optional
from pydantic import BaseModel, Field
from openai import OpenAI

# --- Модели для Долгосрочного Плана ---
class RoadmapPhase(BaseModel):
    phase_name: str = Field(..., description="Название этапа (например 'Месяц 1: Грамматика')")
    description: str = Field(..., description="Что именно нужно сделать в этот период")
    duration_weeks: int = Field(..., description="Длительность этапа в неделях")
    key_topics: List[str] = Field(..., description="Ключевые темы")

class StrategicRoadmap(BaseModel):
    goal_name: str
    total_duration_months: int
    phases: List[RoadmapPhase]

# --- Модели для Недельного планирования (старые) ---
class SubTask(BaseModel):
    title: str = Field(alias="task")
    color_category: str
    estimated_minutes: int
    suggested_day_offset: int
    priority: str
    model_config = {"populate_by_name": True}

class WeeklyPlan(BaseModel):
    tasks: List[SubTask]

class StrategistAgent:
    def __init__(self):
        self.client = OpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Strategist"}
        )
        self.model = "google/gemini-3-flash-preview" 

    def create_long_term_roadmap(self, goal_description: str) -> StrategicRoadmap:
        """Создает стратегию на месяцы вперед."""
        prompt = """
        Ты — Стратег. Твоя задача — составить ДОЛГОСРОЧНЫЙ план (Roadmap).
        Не пытайся расписать каждый день. Распиши ЭТАПЫ (Phases).
        
        Пример: Если цель "Английский за 7 месяцев", разбей её на 3-4 этапа (Foundations, Practice, Advanced и т.д.).
        
        ВЕРНИ JSON ОБЪЕКТ:
        {
            "goal_name": "...",
            "total_duration_months": 7,
            "phases": [
                {
                    "phase_name": "Month 1-2: Grammar refresh",
                    "description": "Повторение времен и базовой лексики",
                    "duration_weeks": 8,
                    "key_topics": ["Past Simple", "Present Perfect", "Topic: Family"]
                }
            ]
        }
        """
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": prompt}, {"role": "user", "content": goal_description}],
                response_format={"type": "json_object"}
            )
            return StrategicRoadmap.model_validate_json(resp.choices[0].message.content)
        except Exception as e:
            return StrategicRoadmap(goal_name=goal_description, total_duration_months=0, phases=[])

    def create_weekly_tasks(self, phase_description: str, user_constraints: str) -> WeeklyPlan:
        """Создает конкретные задачи на НЕДЕЛЮ на основе текущего этапа."""
        prompt = """
        Ты — Тактик. У нас есть текущий этап долгосрочной цели.
        Твоя задача — составить список задач ТОЛЬКО НА ОДНУ НЕДЕЛЮ.
        
        Входные данные:
        - Текущий этап: {phase_description}
        - Ограничения: {user_constraints}
        
        ВЕРНИ JSON:
        {
            "tasks": [
                {"title": "Урок 1", "color_category": "study", "estimated_minutes": 60, "priority": "high", "suggested_day_offset": 0}
            ]
        }
        """
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": prompt.format(phase_description=phase_description, user_constraints=user_constraints)},
                    {"role": "user", "content": "Составь план на неделю."}
                ],
                response_format={"type": "json_object"}
            )
            return WeeklyPlan.model_validate_json(resp.choices[0].message.content)
        except Exception as e:
            return WeeklyPlan(tasks=[])