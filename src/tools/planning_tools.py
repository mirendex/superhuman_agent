"""
Инструменты для стратегического планирования.

Архитектура:
- Lazy Loading: агенты и память создаются при первом использовании, а не при импорте модуля
- Service Locator: функции get_strategist() и get_memory() для получения экземпляров
- Это избегает побочных эффектов при импорте и упрощает тестирование
"""

from __future__ import annotations

import json
import pendulum
from typing import Optional, TYPE_CHECKING
from sqlalchemy import or_

from src.database.memory import AgentMemory, UserFact
from src.tools.calendar_tools import GoogleCalendarManager

if TYPE_CHECKING:
    from src.agents.strategist import StrategistAgent


# --- Lazy Loading через Service Locator ---
_strategist: Optional["StrategistAgent"] = None
_memory: Optional[AgentMemory] = None


def get_strategist() -> "StrategistAgent":
    """
    Lazy-загрузка StrategistAgent.
    Агент создаётся только при первом вызове, а не при импорте модуля.
    """
    global _strategist
    if _strategist is None:
        from src.agents.strategist import StrategistAgent
        _strategist = StrategistAgent()
    return _strategist


def get_memory() -> AgentMemory:
    """
    Lazy-загрузка AgentMemory.
    Память создаётся только при первом вызове.
    """
    global _memory
    if _memory is None:
        _memory = AgentMemory()
    return _memory


def set_strategist(strategist: "StrategistAgent") -> None:
    """
    Позволяет внедрить mock-объект для тестирования.
    """
    global _strategist
    _strategist = strategist


def set_memory(memory: AgentMemory) -> None:
    """
    Позволяет внедрить mock-объект для тестирования.
    """
    global _memory
    _memory = memory

# --- ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ ОЧИСТКИ ---
def _clean_planning_artifacts() -> int:
    """
    Удаляет временные JSON-дампы (черновики), чтобы они не становились 'зомби-фактами'
    и не противоречили утвержденной стратегии.
    """
    memory = get_memory()
    s = memory.Session()
    try:
        # Ищем факты, которые начинаются с технических заголовков
        artifacts = s.query(UserFact).filter(
            or_(
                UserFact.fact_text.like("TEMP_HIERARCHY%"),
                UserFact.fact_text.like("TEMP_ROADMAP%"),
                UserFact.fact_text.like("TEMP_STRATEGY%")
            )
        ).all()
        
        count = len(artifacts)
        for art in artifacts:
            s.delete(art)
        
        s.commit()
        return count
    except Exception as e:
        print(f"Cleanup error: {e}")
        return 0
    finally:
        s.close()

# --- 1. СОЗДАНИЕ ИЕРАРХИИ ---
async def create_goal_hierarchy_tool(args: dict):
    """
    Шаг 1: Генерирует дерево целей.
    """
    goal = args.get("goal")
    memory = get_memory()
    strategist = get_strategist()
    
    # Сначала чистим старые черновики, чтобы не смешивать контексты
    _clean_planning_artifacts()
    
    hierarchy = strategist.create_goal_hierarchy(goal)
    if not hierarchy.pillars:
        return "⚠️ Не удалось создать структуру. Попробуй уточнить цель."
    
    # Сохраняем новый черновик
    await memory.save_fact(f"TEMP_HIERARCHY_JSON: {hierarchy.model_dump_json()}", category="planning_temp")

    report = f"🌳 <b>ДЕРЕВО ЦЕЛЕЙ: {hierarchy.main_goal}</b>\n\n"
    for pillar in hierarchy.pillars:
        report += f"🔹 <b>{pillar.category_name}</b>\n"
        for obj in pillar.objectives:
            report += f"   • {obj.title}\n"
        report += "\n"
        
    report += "❓ <b>Утверждаем структуру?</b> (Напиши 'Да' или предложи правки)"
    return report

# --- 2. СОЗДАНИЕ ROADMAP ---
async def create_strategy_tool(args: dict):
    """
    Шаг 2: Генерирует план по месяцам.
    """
    memory = get_memory()
    strategist = get_strategist()
    
    s = memory.Session()
    # Ищем последний актуальный черновик иерархии
    fact = s.query(UserFact).filter(
        UserFact.fact_text.like("TEMP_HIERARCHY_JSON:%")
    ).order_by(UserFact.id.desc()).first()
    s.close()
    
    hierarchy_json = fact.fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact else ""
    roadmap = strategist.create_long_term_roadmap(hierarchy_json)
    
    if not roadmap.phases:
        return "⚠️ Ошибка генерации Roadmap."
    
    # Сохраняем черновик roadmap
    await memory.save_fact(f"TEMP_ROADMAP: {roadmap.model_dump_json()}", category="planning_temp")

    report = f"🗓 <b>ROADMAP (План по месяцам)</b>\n\n"
    for phase in roadmap.phases:
        report += f"🗓 <b>{phase.phase_name}</b>\n"
        report += f"   🎯 <i>{phase.description}</i>\n"
        for topic in phase.key_topics:
            report += f"   • {topic}\n"
        report += "\n"
    return report + "❓ <b>Утверждаем план по месяцам?</b>"

# --- 3. СОХРАНЕНИЕ ---
def save_strategy_tool(args: dict):
    """
    Шаг 3: Финализация и сохранение.
    """
    goal_name = args.get("goal_name")
    memory = get_memory()
    strategist = get_strategist()
    
    # Достаем иерархию для финальной генерации
    s = memory.Session()
    fact = s.query(UserFact).filter(
        UserFact.fact_text.like("TEMP_HIERARCHY_JSON:%")
    ).order_by(UserFact.id.desc()).first()
    s.close()
    
    hierarchy_json = fact.fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact else ""
    
    # Генерируем и сохраняем
    roadmap = strategist.create_long_term_roadmap(hierarchy_json)
    memory.save_goal(roadmap.goal_name, roadmap.model_dump())
    
    # 🔥 ВАЖНО: Удаляем все черновики, так как стратегия утверждена
    deleted_count = _clean_planning_artifacts()
    
    return (
        f"✅ <b>Стратегия '{roadmap.goal_name}' сохранена!</b>\n"
        f"🧹 Очищено временных файлов: {deleted_count}.\n"
        f"Теперь я переключаюсь в режим выполнения."
    )

# --- ИНСТРУМЕНТЫ РЕДАКТИРОВАНИЯ ---
def get_current_strategy_json_tool(args):
    """Возвращает полный raw JSON стратегии."""
    memory = get_memory()
    data = memory.get_active_goal_json()
    if not data: return "Нет активной стратегии."
    return json.dumps(data, ensure_ascii=False)

def update_strategy_tool(args: dict):
    """Инструмент для ПЕРЕЗАПИСИ стратегии."""
    memory = get_memory()
    new_json_str = args.get("new_roadmap_json")
    try:
        if isinstance(new_json_str, str):
            roadmap = json.loads(new_json_str)
        else:
            roadmap = new_json_str
            
        success = memory.update_active_goal_roadmap(roadmap)
        if not success: return "⚠️ Ошибка: Активная цель не найдена в БД."
        
        # 🔥 ВАЖНО: Если мы меняем стратегию вручную, старые черновики (с гитарой)
        # становятся неактуальными и опасными. Удаляем их.
        deleted_count = _clean_planning_artifacts()
        
        return f"✅ Стратегия обновлена. Старые черновики ({deleted_count} шт.) удалены, чтобы не путать память."
    except Exception as e:
        return f"⚠️ Ошибка обновления стратегии: {e}"

# --- 4. ТАКТИКА ---
def create_tactical_plan_tool(args: dict):
    """
    Шаг 4: План на 4 недели.
    """
    strategist = get_strategist()
    focus = args.get("current_month_focus", "Текущие цели")
    tactical = strategist.create_tactical_month(focus)
    if not tactical.weeks: return "⚠️ Ошибка генерации тактики."
    
    report = f"⚡️ <b>ТАКТИЧЕСКИЙ ПЛАН (4 НЕДЕЛИ)</b>\nФокус: {tactical.month_name}\n\n"
    for week in tactical.weeks:
        report += f"📆 <b>{week.week_dates}</b>\n   🚩 <i>{week.week_goal}</i>\n"
        for task in week.key_tasks:
            report += f"   ▫️ {task}\n"
        report += "\n"
        
    return report + "❓ <b>Утверждаем этот план?</b>"

# --- 5. РЕВЬЮ ---
async def perform_weekly_review_tool(args: dict):
    memory = get_memory()
    strategist = get_strategist()
    
    now = pendulum.now()
    start_of_week = now.subtract(days=7).to_date_string()
    
    try:
        calendar_data = await GoogleCalendarManager().list_events(start_of_week, days=7)
    except:
        calendar_data = "Нет доступа к календарю."

    current_focus = await memory.get_active_goals_context()
    result = strategist.perform_weekly_review(current_focus, calendar_data)
    
    await memory.save_weekly_review(
        start_date=start_of_week,
        end_date=now.to_date_string(),
        focus=current_focus[:100], 
        percent=result.completion_percentage,
        summary=result.summary,
        wins=result.key_wins,
        blockers=result.blockers
    )
    
    return (
        f"📊 <b>ИТОГИ НЕДЕЛИ</b>\n"
        f"Прогресс: {result.completion_percentage}%\n"
        f"🏆 <b>Победы:</b> {result.key_wins}\n"
        f"⚠️ <b>Проблемы:</b> {result.blockers}\n\n"
        f"Совет: {result.suggested_changes_for_next_week}"
    )

def perform_monthly_review_tool(args: dict):
    memory = get_memory()
    strategist = get_strategist()
    
    logs = memory.get_month_reviews()
    roadmap = memory.get_active_goals_context()
    analysis = strategist.perform_monthly_reflection(logs, roadmap)
    return f"📅 <b>РЕФЛЕКСИЯ МЕСЯЦА</b>\n\n{analysis}"

def get_my_goals_tool(args):
    memory = get_memory()
    return memory.get_active_goals_context()