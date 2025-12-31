from pydantic import BaseModel, Field
from src.agents.strategist import StrategistAgent

class DecomposeGoalSchema(BaseModel):
    goal: str = Field(..., description="Глобальная цель")

_strategist_instance = None

def get_strategist():
    global _strategist_instance
    if _strategist_instance is None:
        _strategist_instance = StrategistAgent()
    return _strategist_instance

def decompose_goal_tool(args: dict):
    goal_text = args.get("goal")
    strategist = get_strategist()
    
    # Стратег возвращает Pydantic объект GoalPlan
    plan = strategist.create_plan(goal_text)
    
    # Превращаем план в строку, которую легко "прочитать" Главному Агенту
    # чтобы он мог вызвать create_calendar_event для каждого пункта
    plan_str = f"Plan for '{plan.goal_name}':\n"
    for task in plan.tasks:
        plan_str += (
            f"- TASK: {task.title} | "
            f"DURATION: {task.estimated_minutes} min | "
            f"CATEGORY: {task.color_category} | " # Исправил category -> color_category
            f"WHEN: in {task.suggested_day_offset} days\n"
        )
    
    return {
        "status": "success", 
        "structured_plan": plan_str,
        "advice": plan.advice
    }