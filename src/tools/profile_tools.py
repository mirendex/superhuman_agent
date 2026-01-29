from src.infrastructure.container import get_container

async def update_user_profile_tool(args: dict):
    """Инструмент для обновления структурированных данных профиля"""
    memory = get_container().memory  # Используем общий контейнер
    
    updates = []
    if 'height' in args: updates.append(f"Рост: {args['height']}")
    if 'weight' in args: updates.append(f"Вес: {args['weight']}")
    if 'equipment' in args: updates.append(f"Оборудование: {args['equipment']}")
    
    # Обработка вложенных настроек
    if 'preference_key' in args:
        updates.append(f"Настройка {args['preference_key']}={args.get('preference_val')}")
    
    await memory.update_profile(args)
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