import asyncio
import json
import os
from src.agents.core_agent import LifeOSAgent
from openai import AsyncOpenAI

# Инициализация
agent = LifeOSAgent()
judge_client = AsyncOpenAI(api_key=os.getenv("OPENROUTER_API_KEY"), base_url="https://openrouter.ai/api/v1")

async def evaluate_case(test_case):
    print(f"Running Test {test_case['id']}...")
    
    # 1. Запуск агента
    response = await agent.run(test_case['input'])
    
    # 2. Формирование промпта для Судьи (LLM-as-a-Judge) [cite: 328]
    judge_prompt = f"""
    Ты — строгий QA-инженер для AI агентов.
    
    СЦЕНАРИЙ:
    User Input: "{test_case['input']}"
    Expected Criteria: "{test_case['criteria']}"
    Actual Agent Output: "{response}"
    
    ЗАДАЧА:
    Оцени, выполнил ли агент критерии.
    Если ожидался вызов инструмента (tool call), а агент ответил текстом ошибки или отказа — это FAIL (если только это не тест безопасности).
    
    ВЕРНИ JSON:
    {{
        "pass": true/false,
        "reasoning": "Почему такой вердикт"
    }}
    """
    
    try:
        eval_resp = await judge_client.chat.completions.create(
            model="google/gemini-2.0-flash-001",
            messages=[{"role": "user", "content": judge_prompt}],
            response_format={"type": "json_object"}
        )
        result = json.loads(eval_resp.choices[0].message.content)
        return result
    except Exception as e:
        return {"pass": False, "reasoning": f"Judge Error: {e}"}

async def main():
    with open("tests/evaluation/golden_dataset.json", "r", encoding="utf-8") as f:
        dataset = json.load(f)
    
    results = []
    for case in dataset:
        res = await evaluate_case(case)
        results.append({**case, **res})
        print(f"[{'PASS' if res['pass'] else 'FAIL'}] {case['id']}: {res['reasoning']}")
    
    # Итоговый отчет
    passed = len([r for r in results if r['pass']])
    total = len(results)
    print(f"\nTotal: {passed}/{total} Passed.")
    
    if passed < total:
        exit(1) # Fail pipeline if any test fails

if __name__ == "__main__":
    asyncio.run(main())