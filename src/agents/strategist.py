import os
from typing import List
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

class SubTask(BaseModel):
    title: str
    color_category: str = Field(..., description="Категория: work, health, rest, etc.")
    estimated_minutes: int
    priority: str
    suggested_day_offset: int

class GoalPlan(BaseModel):
    goal_name: str
    advice: str
    tasks: List[SubTask]

class StrategistAgent:
    def __init__(self):
        self.client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
        # Используем модель с поддержкой JSON mode
        self.model = "gemini-2.5-flash" 

    def create_plan(self, goal_description: str) -> GoalPlan:
        prompt = f"""
        Разбей цель: "{goal_description}" на конкретные шаги для календаря.
        Используй категории: work, health, english, study, rest, sleep.
        Длительность задач: 30-90 мин.
        """
        
        response = self.client.models.generate_content(
            model=self.model,
            contents=[prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GoalPlan,
                temperature=0.1
            )
        )
        return response.parsed