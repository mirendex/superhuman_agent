import json
from src.agents.strategist import StrategistAgent
from src.database.memory import AgentMemory
from src.tools.calendar_tools import GoogleCalendarManager

_strategist = StrategistAgent()
_memory = AgentMemory()

# --- 1. СОЗДАНИЕ ИЕРАРХИИ ---
def create_goal_hierarchy_tool(args: dict):
    """
    Шаг 1: Генерирует дерево целей.
    Принимает: goal (строка)
    """
    goal = args.get("goal")
    
    # Стратег сам прочитает профиль из БД
    hierarchy = _strategist.create_goal_hierarchy(goal)
    if not hierarchy.pillars:
        return "⚠️ Не удалось создать структуру. Попробуй уточнить цель."
    
    # Сохраняем результат как временный факт, чтобы использовать на Шаге 2
    # Это ключевой момент для передачи контекста между инструментами без участия LLM
    _memory.save_fact(f"TEMP_HIERARCHY_JSON: {hierarchy.model_dump_json()}", category="planning_temp")

    # Формируем красивый отчет для пользователя
    report = f"🌳 <b>ДЕРЕВО ЦЕЛЕЙ: {hierarchy.main_goal}</b>\n\n"
    for pillar in hierarchy.pillars:
        report += f"🔹 <b>{pillar.category_name}</b>\n"
        for obj in pillar.objectives:
            report += f"   • {obj.title}\n"
        report += "\n"
        
    report += "❓ <b>Утверждаем структуру?</b> (Напиши 'Да' или предложи правки)"
    return report

# --- 2. СОЗДАНИЕ ROADMAP ---
def create_strategy_tool(args: dict):
    """
    Шаг 2: Генерирует план по месяцам.
    """
    # Пытаемся найти JSON иерархии в памяти (сохраненный на шаге 1)
    s = _memory.Session()
    fact = s.query(_memory.UserFact).filter(
        _memory.UserFact.fact_text.like("TEMP_HIERARCHY_JSON:%")
    ).order_by(_memory.UserFact.id.desc()).first()
    s.close()
    hierarchy_json = fact.fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact else ""
    roadmap = _strategist.create_long_term_roadmap(hierarchy_json)
    
    if not roadmap.phases:
        return "⚠️ Ошибка генерации Roadmap."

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
    Шаг 3: Финализация и сохранение в таблицу StrategicGoal.
    """
    goal_name = args.get("goal_name")
    refined_details = args.get("refined_details", "")
    
    # Чтобы сохранить чистоту, мы перегенерируем roadmap с учетом финальных правок (refined_details)
    # Или, если правок нет, можно было бы сохранить предыдущий JSON. 
    # Но надежнее пересоздать.
    
    # Достаем иерархию
    s = _memory.Session()
    fact = s.query(_memory.UserFact).filter(
        _memory.UserFact.fact_text.like("TEMP_HIERARCHY_JSON:%")
    ).order_by(_memory.UserFact.id.desc()).first()
    s.close()
    hierarchy_json = fact.fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact else ""
    roadmap = _strategist.create_long_term_roadmap(hierarchy_json)
    _memory.save_goal(roadmap.goal_name, roadmap.model_dump())
    
    return (
        f"✅ <b>Стратегия '{roadmap.goal_name}' сохранена!</b>\n"
        f"Теперь я переключаюсь в режим выполнения.\n"
        f"Следующий шаг — создать тактический план на ближайшие 4 недели."
    )

# --- НОВЫЕ ИНСТРУМЕНТЫ ДЛЯ РЕДАКТИРОВАНИЯ ---
def get_current_strategy_json_tool(args):
    """Возвращает полный raw JSON стратегии для анализа и правки."""
    data = _memory.get_active_goal_json()
    if not data: return "Нет активной стратегии."
    return json.dumps(data, ensure_ascii=False)

def update_strategy_tool(args: dict):
    """Инструмент для ПЕРЕЗАПИСИ стратегии."""
    new_json_str = args.get("new_roadmap_json")
    try:
        if isinstance(new_json_str, str):
            roadmap = json.loads(new_json_str)
        else:
            roadmap = new_json_str
            
        success = _memory.update_active_goal_roadmap(roadmap)
        if not success: return "⚠️ Ошибка: Активная цель не найдена в БД."
        return "✅ Стратегия в базе данных успешно обновлена."
    except Exception as e:
        return f"⚠️ Ошибка обновления стратегии: {e}"

# --- 4. ТАКТИКА ---
def create_tactical_plan_tool(args: dict):
    """
    Шаг 4: План на 4 недели.
    """
    focus = args.get("current_month_focus", "Текущие цели")
    tactical = _strategist.create_tactical_month(focus)
    if not tactical.weeks: return "⚠️ Ошибка генерации тактики."
    
    report = f"⚡️ <b>ТАКТИЧЕСКИЙ ПЛАН (4 НЕДЕЛИ)</b>\nФокус: {tactical.month_name}\n\n"
    for week in tactical.weeks:
        report += f"📆 <b>{week.week_dates}</b>\n   🚩 <i>{week.week_goal}</i>\n"
        for task in week.key_tasks:
            report += f"   ▫️ {task}\n"
        report += "\n"
        
    return report + "❓ <b>Утверждаем этот план?</b> (После этого я буду использовать его для еженедельных ревью)"

# --- 5. РЕВЬЮ ---
def perform_weekly_review_tool(args: dict):
    """
    Анализ недели (Вызывается планировщиком или вручную).
    """
    import pendulum
    now = pendulum.now()
    start_of_week = now.subtract(days=7).to_date_string()
    
    # 1. Читаем календарь
    try:
        calendar_data = GoogleCalendarManager().list_events(start_of_week, days=7)
    except:
        calendar_data = "Нет доступа к календарю."

    # 2. Получаем текущую активную цель
    current_focus = _memory.get_active_goals_context()
    
    # 3. Анализ
    result = _strategist.perform_weekly_review(current_focus, calendar_data)
    
    # 4. Сохранение лога
    _memory.save_weekly_review(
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
    logs = _memory.get_month_reviews()
    roadmap = _memory.get_active_goals_context()
    analysis = _strategist.perform_monthly_reflection(logs, roadmap)
    return f"📅 <b>РЕФЛЕКСИЯ МЕСЯЦА</b>\n\n{analysis}"

def get_my_goals_tool(args):
    return _memory.get_active_goals_context()