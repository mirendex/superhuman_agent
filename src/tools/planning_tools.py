from src.agents.strategist import StrategistAgent
from src.database.memory import AgentMemory

_strategist = StrategistAgent()
_memory = AgentMemory()

def create_strategy_tool(args: dict):
    goal = args.get("goal")
    roadmap = _strategist.create_long_term_roadmap(goal)
    
    if not roadmap.phases:
        return "Ошибка составления плана."

    # Форматируем в HTML
    report = f"🗺 <b>СТРАТЕГИЯ:</b> {roadmap.goal_name} ({roadmap.total_duration_months} мес)\n\n"
    for i, phase in enumerate(roadmap.phases, 1):
        report += (
            f"🔹 <b>Этап {i}: {phase.phase_name}</b> ({phase.duration_weeks} нед)\n"
            f"   📝 {phase.description}\n"
            f"   🔑 Темы: {', '.join(phase.key_topics)}\n\n"
        )
    
    report += "❓ Если план нравится, скажи 'Сохрани план'."
    return report

def save_strategy_tool(args: dict):
    goal = args.get("goal_name") 
    roadmap = _strategist.create_long_term_roadmap(goal)
    _memory.save_goal(roadmap.goal_name, roadmap.model_dump())
    
    return f"✅ Стратегия '<b>{goal}</b>' сохранена.\nТеперь скажи 'Спланируй следующую неделю'."

def get_my_goals_tool(args):
    goals = _memory.get_active_goals()
    if not goals: return "Нет активных целей."
    
    report = "🎯 <b>Твои активные цели:</b>\n"
    for g in goals:
        phases_cnt = len(g['roadmap']['phases'])
        report += f"- {g['name']} (Этапов: {phases_cnt})\n"
    return report
