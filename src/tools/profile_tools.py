from src.database.memory import AgentMemory

_memory = AgentMemory()

def update_user_profile_tool(args: dict):
    """Инструмент для обновления данных о пользователе"""
    updates = []
    if 'height' in args: updates.append(f"Рост: {args['height']}")
    if 'weight' in args: updates.append(f"Вес: {args['weight']}")
    if 'equipment' in args: updates.append(f"Оборудование: {args['equipment']}")
    if 'preference_key' in args: updates.append(f"Настройка {args['preference_key']}={args['preference_val']}")
    
    _memory.update_profile(args)
    return f"✅ Профиль обновлен: {', '.join(updates)}"

def save_user_fact_tool(args: dict):
    """Инструмент для запоминания факта"""
    fact = args.get('fact')
    category = args.get('category', 'general')
    _memory.save_fact(fact, category)
    return f"💾 Запомнил факт: {fact}"

def get_full_profile_tool(args):
    return _memory.get_profile_str()