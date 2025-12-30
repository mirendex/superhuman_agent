import os
from typing import List
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from loguru import logger

class SubTask(BaseModel):
    title: str = Field(..., description="Название задачи")
    category: str = Field(..., description="Категория: home, english, morning, commute, college, rest, sleep, work")
    estimated_minutes: int = Field(..., description="Длительность (макс 90 минут)")
    priority: str = Field(..., description="high, medium, low")
    suggested_day_offset: int = Field(..., description="Сдвиг в днях от начала проекта")

class GoalPlan(BaseModel):
    goal_name: str
    advice: str
    tasks: List[SubTask]

class StrategistAgent:
    def __init__(self):
        self.client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
        self.model = "gemini-2.0-flash-exp" 

    def create_plan(self, goal_description: str) -> GoalPlan:
        logger.info(f"Strategist analyzing goal: {goal_description}")

        prompt = f"""
        Ты — системный архитектор планирования. Разбей цель: "{goal_description}"
        
        СТРОГИЕ ПРАВИЛА:
        1. ATOMIC TASKS: Каждая задача строго от 30 до 90 минут. 
           Если нужно 3 часа — сделай "Этап 1 (90 мин)" и "Этап 2 (90 мин)".
        2. РАСПРЕДЕЛЕНИЕ: Не планируй больше 3-х задач на один день (offset).
        3. КАТЕГОРИИ: Используй только разрешенные (home, english, morning, commute, college, rest, sleep, work).
        """

        response = self.client.models.generate_content(
            model=self.model,
            contents=[prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GoalPlan,
                temperature=0.2
            )
        )
        return response.parsed