import asyncio
import json
import os
from src.agents.core_agent import LifeOSAgent
from openai import AsyncOpenAI

# Инициализация
agent = LifeOSAgent()
judge_client = AsyncOpenAI(
    api_key=os.getenv("OPENROUTER_API_KEY"), 
    base_url="https://openrouter.ai/api/v1"
)

async def evaluate_case(test_case):
    print(f"Running Test {test_case['id']}...")
    
    # 1. Запуск агента
    # Агент выполняет логику, вызывает мок-тулы и возвращает финальный ответ
    response = await agent.run(test_case['input'])
    
    # 2. Формирование промпта для Судьи (LLM-as-a-Judge)
    # ОБНОВЛЕННЫЙ ПРОМПТ: Учим судью понимать контекст действий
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
    with open("tests/evaluation/golden_dataset.json", "r", encoding="utf-8") as f:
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