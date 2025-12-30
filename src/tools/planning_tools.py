from pydantic import BaseModel, Field
from src.agents.strategist import StrategistAgent

# Схема входных данных для инструмента
class DecomposeGoalSchema(BaseModel):
    goal: str = Field(..., description="Описание глобальной цели (например, 'Выучить Python' или 'Похудеть к лету')")

# --- LAZY SINGLETON PATTERN ---
# Мы не создаем агента сразу. Мы создаем пустую переменную.
_strategist_instance = None

def get_strategist():
    """
    Создает или возвращает уже созданного стратега.
    Гарантирует, что к моменту создания .env уже загружен.
    """
    global _strategist_instance
    if _strategist_instance is None:
        _strategist_instance = StrategistAgent()
    return _strategist_instance

def decompose_goal_tool(args: dict):
    """
    Инструмент, который вызывает Стратега для планирования.
    Возвращает текстовое представление плана, чтобы LifeOS мог показать его юзеру.
    """
    goal_text = args.get("goal")
    
    # Получаем стратега только в момент вызова инструмента!
    strategist = get_strategist()
    
    # Запускаем мыслительный процесс
    plan = strategist.create_plan(goal_text)
    
    # Форматируем результат в строку
    report = f"План достижения цели '{plan.goal_name}':\n"
    report += f"💡 Совет: {plan.advice}\n\n"
    report += "Задачи:\n"
    
    for i, task in enumerate(plan.tasks, 1):
        prio_icon = "🔥" if task.priority == 'high' else "📋"
        # Добавляем инфо о днях
        day_info = "СЕГОДНЯ/ЗАВТРА" if task.suggested_day_offset <= 1 else f"Через {task.suggested_day_offset} дн."
        
        report += f"{i}. {prio_icon} [День: {day_info}] {task.title} ({task.estimated_minutes} мин)\n"
    
    # Возвращаем результат
    return {
        "status": "success", 
        "message": report, 
        # Можно вернуть raw_plan, если захотим потом программно обрабатывать
        "raw_plan": plan.model_dump() 
    }