import asyncio
import os
import sys
import json
from dotenv import load_dotenv

# Добавляем корневую директорию в путь, чтобы работали импорты из src
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Загружаем переменные окружения
load_dotenv()

from src.database.memory import AgentMemory, UserFact
from src.agents.core_agent import LifeOSAgent

# Цвета для терминала
CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
RESET = "\033[0m"
BOLD = "\033[1m"

async def inspect_what_agent_sees():
    print(f"{BOLD}🕵️‍♂️  ИНСПЕКЦИЯ КОНТЕКСТА АГЕНТА (FULL DEBUG){RESET}\n")
    
    # 1. Инициализируем память и агента
    memory = AgentMemory()
    agent = LifeOSAgent()
    
    # --- ЧАСТЬ А: ИСТОРИЯ ЧАТА ---
    print(f"{CYAN}📜 1. ИСТОРИЯ ДИАЛОГА (get_recent_history):{RESET}")
    print(f"   (Показываю последние 10 сообщений полностью)\n")
    
    # Берем последние 10 сообщений
    history = memory.get_recent_history(limit=10) 
    
    if not history:
        print(f"   {RED}(История пуста){RESET}")
    else:
        for i, msg in enumerate(history):
            role = msg.get('role', 'unknown').upper()
            content = msg.get('content', '')
            
            # Выбираем цвет в зависимости от роли
            color = GREEN if role == 'USER' else YELLOW
            role_icon = "👤" if role == 'USER' else "🤖"
            
            print(f"{color}{BOLD}[{i+1}] {role_icon} {role}:{RESET}")
            print(f"{content}")
            print("-" * 40)
            
    # Подсчет токенов истории
    hist_tokens = memory.count_history_tokens()
    print(f"\n   📊 Токенов в истории чата: {BOLD}~{hist_tokens}{RESET}")

    # --- ЧАСТЬ Б: СИСТЕМНЫЙ КОНТЕКСТ ---
    print(f"\n{CYAN}🌍 2. СИСТЕМНЫЙ КОНТЕКСТ (ПРОМПТ):{RESET}")
    print("   (То, что агент видит ПЕРЕД историей: профиль, календарь, цели)\n")
    
    # Строим контекст
    context_str = await agent._construct_context()
    
    print(f"{BOLD}{'-'*20} НАЧАЛО КОНТЕКСТА {'-'*20}{RESET}")
    print(context_str)
    print(f"{BOLD}{'-'*20} КОНЕЦ КОНТЕКСТА {'-'*20}{RESET}")
    
    # Оценка токенов контекста
    ctx_tokens = memory.count_tokens(context_str)
    
    # --- ЧАСТЬ В: ПРОВЕРКА СОХРАНЕННЫХ ФАКТОВ (ТАКТИКА) ---
    print(f"\n{CYAN}🧠 3. ПРОВЕРКА ПАМЯТИ (ФАКТЫ О ТАКТИКЕ):{RESET}")
    with memory.session_scope() as s:
        # Ищем факты, связанные со стратегией или тактикой
        facts = s.query(UserFact).filter(
            (UserFact.category == "strategy_tactics") | 
            (UserFact.fact_text.like("%ACTIVE_TACTICS_JSON%"))
        ).all()
        
        if facts:
            for f in facts:
                print(f"   🔹 [ID: {f.id}] Категория: {f.category}")
                print(f"      Текст (кратко): {f.fact_text[:150]}...")
        else:
            print(f"   {RED}❌ Факты с тактикой (strategy_tactics) не найдены.{RESET}")

    # --- ИТОГО ---
    total_tokens = hist_tokens + ctx_tokens
    print(f"\n{BOLD}Σ  ИТОГО БУДЕТ ОТПРАВЛЕНО LLM:{RESET} ~{total_tokens} токенов")
    
    # Предупреждение о лимитах
    if total_tokens > 10000:
        print(f"{RED}⚠️ ВНИМАНИЕ: Очень большой контекст! Может быть дорого.{RESET}")
    elif total_tokens > 5000:
        print(f"{YELLOW}⚠️ Внимание: Контекст растет.{RESET}")
    else:
        print(f"{GREEN}✅ Размер контекста в норме.{RESET}")

if __name__ == "__main__":
    asyncio.run(inspect_what_agent_sees())