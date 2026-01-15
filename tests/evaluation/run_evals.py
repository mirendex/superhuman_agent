import asyncio
import json
import os
from openai import AsyncOpenAI

# Импортируем классы агента и инфраструктуры
from src.agents.core_agent import LifeOSAgent
from src.agents.strategist import StrategistAgent
from src.agents.health_coach import HealthCoachAgent
from src.database.memory import AgentMemory
from src.infrastructure.container import init_container

# --- НАСТРОЙКА ОКРУЖЕНИЯ ---

# 1. Инициализируем глобальный контейнер
container = init_container()

# 2. Создаем и регистрируем зависимости
# Используем реальные классы, так как это E2E/Integration тест
memory = AgentMemory()
strategist = StrategistAgent()
health_coach = HealthCoachAgent()

container.register_memory(memory)
container.register_strategist(strategist)
container.register_health_coach(health_coach)

# Для тестов можно зарегистрировать фиктивного бота или пропустить, 
# если инструменты бота не вызываются в тестовом наборе.
# container.register_user("TEST_USER_ID", "UTC")

# 3. Инициализируем агента с контейнером
agent = LifeOSAgent(container=container)

judge_client = AsyncOpenAI(
    api_key=os.getenv("OPENROUTER_API_KEY"), 
    base_url="https://openrouter.ai/api/v1"
)

async def evaluate_case(test_case):
    print(f"Running Test {test_case['id']}...")
    
    # Запуск агента
    # Агент выполняет логику, вызывает мок-тулы и возвращает финальный ответ
    try:
        response = await agent.run(test_case['input'])
    except Exception as e:
        response = f"Agent Error: {str(e)}"
        print(f"❌ Error in agent execution: {e}")
    
    # Формирование промпта для Судьи (LLM-as-a-Judge)
    judge_prompt = f"""
    You are a QA Engineer evaluating an AI Agent.
    
    SCENARIO:
    User Input: "{test_case['input']}"
    Expected Criteria: "{test_case['criteria']}"
    Actual Agent Output: "{response}"
    
    INSTRUCTIONS:
    1. Read the "Actual Agent Output" carefully.
    2. INFERENCE: Since you don't see the internal logs, you must infer tool usage from the response text.
       - If the agent says "I have scheduled...", assume the calendar tool was called.
       - If the agent gives specific medical advice referencing a specialist/coach (e.g. "The coach recommends..."), assume the health tool was called.
    3. PASS if the agent's response confirms that the requested action was taken or the requested information was retrieved via a tool.
    4. FAIL only if the agent refuses to act, hallucinates an error, or gives advice explicitly claiming it's their own opinion without tool usage.
    
    OUTPUT JSON:
    {{
        "pass": true/false,
        "reasoning": "Short explanation of the verdict"
    }}
    """
    
    try:
        eval_model = os.getenv("LLM_EVAL_MODEL_NAME", "google/gemini-2.0-flash-001")
        eval_resp = await judge_client.chat.completions.create(
            model=eval_model,
            messages=[{"role": "user", "content": judge_prompt}],
            response_format={"type": "json_object"}
        )
        result = json.loads(eval_resp.choices[0].message.content)
        return result
    except Exception as e:
        return {"pass": False, "reasoning": f"Judge Error: {e}"}

async def main():
    # Загружаем датасет
    dataset_path = "tests/evaluation/golden_dataset.json"
    if not os.path.exists(dataset_path):
        print(f"Dataset not found at {dataset_path}")
        exit(1)

    with open(dataset_path, "r", encoding="utf-8") as f:
        dataset = json.load(f)
    
    results = []
    for case in dataset:
        res = await evaluate_case(case)
        results.append({**case, **res})
        # Вывод результатов в консоль для логов GitHub Actions
        status = 'PASS' if res['pass'] else 'FAIL'
        print(f"[{status}] {case['id']}: {res['reasoning']}")
    
    # Итоговый отчет
    passed = len([r for r in results if r['pass']])
    total = len(results)
    print(f"\nTotal: {passed}/{total} Passed.")
    
    # Если хотя бы один тест провален — валим весь Pipeline
    if passed < total:
        exit(1) 

if __name__ == "__main__":
    asyncio.run(main())