import pendulum
from apscheduler.triggers.cron import CronTrigger
from src.infrastructure.container import get_container
from src.utils.logger import logger

async def update_user_profile_tool(args: dict):
    """Инструмент для обновления структурированных данных профиля"""
    container = get_container()
    profile_repo = container.profile_repo
    
    updates = []
    if 'height' in args: updates.append(f"Рост: {args['height']}")
    if 'weight' in args: updates.append(f"Вес: {args['weight']}")
    if 'equipment' in args: updates.append(f"Оборудование: {args['equipment']}")
    
    # Обработка вложенных настроек
    pref_key = args.get('preference_key')
    pref_val = args.get('preference_val')
    
    if pref_key:
        updates.append(f"Настройка {pref_key}={pref_val}")
        
        # --- СПЕЦИАЛЬНАЯ ЛОГИКА ДЛЯ ВРЕМЕНИ БРИФА ---
        if pref_key == 'evening_review_time':
            try:
                # Ожидаем формат HH:MM
                dt = pendulum.parse(pref_val)
                hour, minute = dt.hour, dt.minute
                
                # Проверяем, есть ли зарегистрированный планировщик
                if container.has_scheduler():
                    scheduler = container.scheduler
                    if scheduler.get_job("daily_review"):
                        scheduler.reschedule_job(
                            "daily_review",
                            trigger=CronTrigger(hour=hour, minute=minute, timezone=container.user_tz)
                        )
                        updates.append(f"⏰ Задача daily_review перенесена на {hour:02d}:{minute:02d}")
                    else:
                        updates.append("⚠️ Задача daily_review не найдена в планировщике (будет применено при перезапуске)")
                else:
                    logger.warning("Scheduler not available, skipping job reschedule")
                    
            except Exception as e:
                logger.error(f"Failed to reschedule daily review: {e}")
                return f"⚠️ Ошибка формата времени: {e}. Используй HH:MM."
    
    await profile_repo.update_profile_fields(args)
    return f"✅ Профиль обновлен: {', '.join(updates)}"

async def save_user_fact_tool(args: dict):
    """Инструмент для запоминания факта"""
    memory = get_container().memory
    fact = args.get('fact')
    category = args.get('category', 'general')
    await memory.save_fact(fact, category)
    return f"💾 Запомнил факт: {fact}"

async def get_knowledge_base_tool(args: dict):
    """Показывает список фактов, чтобы узнать их ID перед удалением/правкой"""
    memory = get_container().memory
    return await memory.get_all_facts_with_ids()

async def manage_memory_tool(args: dict):
    """Инструмент для удаления или изменения фактов по ID"""
    memory = get_container().memory
    action = args.get("action") # delete / edit
    fact_id = args.get("fact_id")
    
    # Защита от передачи строки вместо числа
    try:
        f_id = int(fact_id)
    except:
        return "⚠️ Ошибка: ID факта должен быть числом."

    if action == "delete":
        return await memory.delete_fact(f_id)
    
    elif action == "edit":
        new_text = args.get("new_text")
        if not new_text:
            return "⚠️ Для редактирования нужен new_text."
        return await memory.edit_fact(f_id, new_text)
    
    return "⚠️ Неизвестное действие. Используй 'delete' или 'edit'."

async def forget_topic_tool(args: dict):
    """
    Мощный инструмент забвения. Удаляет все воспоминания, связанные с темой.
    Использовать, когда пользователь ОТМЕНЯЕТ цель (например: "не хочу учить гитару").
    """
    memory = get_container().memory
    topic = args.get("topic")
    if not topic:
        return "⚠️ Укажите topic."
    
    # Можно добавить "safeguard" - сохранить удаленное в лог-файл, если нужно
    return await memory.delete_facts_by_topic(topic)

async def get_full_profile_tool(args):
    memory = get_container().memory
    return await memory.get_profile_str()