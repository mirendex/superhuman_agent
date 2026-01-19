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

async def evaluate_case(test_case, agent, judge_client):
    print(f"Running Test {test_case['id']}...")
    
    # Запуск агента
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
    # --- НАСТРОЙКА ОКРУЖЕНИЯ (ВНУТРИ LOOP) ---
    print("🚀 Initializing test environment...")
    
    container = init_container()
    memory = AgentMemory()
    strategist = StrategistAgent()
    health_coach = HealthCoachAgent()

    container.register_memory(memory)
    container.register_strategist(strategist)
    container.register_health_coach(health_coach)
    # Mock user for tests
    container.register_user("TEST_USER_ID", "UTC")

    agent = LifeOSAgent(container=container)
    
    judge_client = AsyncOpenAI(
        api_key=os.getenv("OPENROUTER_API_KEY"), 
        base_url="https://openrouter.ai/api/v1"
    )

    try:
        # Загружаем датасет
        dataset_path = "tests/evaluation/golden_dataset.json"
        if not os.path.exists(dataset_path):
            print(f"Dataset not found at {dataset_path}")
            exit(1)

        with open(dataset_path, "r", encoding="utf-8") as f:
            dataset = json.load(f)
        
        results = []
        for case in dataset:
            # Передаем созданные ресурсы в функцию теста
            res = await evaluate_case(case, agent, judge_client)
            results.append({**case, **res})
            status = 'PASS' if res['pass'] else 'FAIL'
            print(f"[{status}] {case['id']}: {res['reasoning']}")
        
        passed = len([r for r in results if r['pass']])
        total = len(results)
        print(f"\nTotal: {passed}/{total} Passed.")
        
        if passed < total:
            exit(1)

    finally:
        # 🔥 CLEANUP: Обязательно закрываем соединения, иначе скрипт зависнет
        print("🧹 Cleaning up resources...")
        
        # 1. Закрываем пул БД
        await memory.engine.dispose()
        
        # 2. Закрываем HTTP клиенты агентов
        await agent.client.close()
        await judge_client.close()
        
        # Закрываем клиентов зависимых агентов, если они создали свои сессии
        # (Strategist и HealthCoach создают свои экземпляры AsyncOpenAI)
        if hasattr(strategist, 'llm') and hasattr(strategist.llm, 'client'):
            # StructuredLLMClient -> Instructor -> AsyncOpenAI -> AsyncClient
            # Instructor не имеет явного close, но мы можем попытаться закрыть базовый клиент если есть доступ
            # В данном случае полагаемся на то, что основные тяжелые ресурсы это DB и LifeOSAgent
            pass
            
        if hasattr(health_coach, 'client'):
            await health_coach.client.close()

if __name__ == "__main__":
    asyncio.run(main())