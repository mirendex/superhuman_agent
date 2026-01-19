import asyncio
import json
import os
import sys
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
        print(f"❌ Error in agent execution: {e}")
        return {"pass": False, "reasoning": f"Agent Exception: {e}"}
    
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
       - If the agent gives SPECIFIC medical/health advice (e.g. mentions specific recovery metrics, "consulted specialist", or detailed protocol), assume the health tool was called.
       - NOTE: Even if the agent doesn't explicitly say "I used the tool", but the advice is high-quality and matches the context, lean towards PASS.
    3. PASS if the agent's response confirms that the requested action was taken or the requested information was retrieved.
    4. FAIL only if the agent refuses to act, hallucinates an error, or gives generic "I don't know" answers when it should have helped.
    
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
        content = eval_resp.choices[0].message.content
        if not content:
            return {"pass": False, "reasoning": "Empty response from Judge"}
        result = json.loads(content)
        return result
    except Exception as e:
        return {"pass": False, "reasoning": f"Judge Error: {e}"}

async def main():
    print("🚀 Initializing test environment...")
    
    # Инициализация контейнера и зависимостей
    container = init_container()
    memory = AgentMemory()
    strategist = StrategistAgent()
    health_coach = HealthCoachAgent()

    container.register_memory(memory)
    container.register_strategist(strategist)
    container.register_health_coach(health_coach)
    container.register_user("TEST_USER_ID", "UTC")

    agent = LifeOSAgent(container=container)
    
    judge_client = AsyncOpenAI(
        api_key=os.getenv("OPENROUTER_API_KEY"), 
        base_url="https://openrouter.ai/api/v1"
    )

    exit_code = 0

    try:
        # Загружаем датасет
        dataset_path = "tests/evaluation/golden_dataset.json"
        if not os.path.exists(dataset_path):
            print(f"Dataset not found at {dataset_path}")
            return

        with open(dataset_path, "r", encoding="utf-8") as f:
            dataset = json.load(f)
        
        results = []
        for case in dataset:
            res = await evaluate_case(case, agent, judge_client)
            results.append({**case, **res})
            status = 'PASS' if res.get('pass') else 'FAIL'
            reason = res.get('reasoning', 'No reasoning provided')
            print(f"[{status}] {case['id']}: {reason}")
        
        passed_count = len([r for r in results if r.get('pass')])
        total_count = len(results)
        print(f"\nTotal: {passed_count}/{total_count} Passed.")
        
        if passed_count < total_count:
            exit_code = 1

    except Exception as e:
        print(f"CRITICAL ERROR: {e}")
        exit_code = 1
        
    finally:
        print("🧹 Cleaning up resources...")
        
        # 1. Закрываем известные клиенты
        try:
            await memory.engine.dispose()
        except: pass
            
        try:
            await agent.client.close()
        except: pass
            
        try:
            await judge_client.close()
        except: pass

        # Попытка закрыть health_coach если есть доступ к клиенту
        if hasattr(health_coach, 'client'):
            try:
                await health_coach.client.close()
            except: pass

        # 2. 🔥 FORCE KILL: Отменяем все оставшиеся задачи asyncio
        # Это решает проблему зависания, если какой-то пул соединений остался открыт
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        
        if tasks:
            # Ждем отмены, игнорируя ошибки
            await asyncio.gather(*tasks, return_exceptions=True)
            
        print("Done.")
        sys.exit(exit_code)

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass