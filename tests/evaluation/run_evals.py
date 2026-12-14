import asyncio
import json
import os
import sys
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

DEFAULT_EVAL_MODEL = (
    os.getenv("LLM_EVAL_MODEL_NAME")
    or os.getenv("LLM_MODEL_NAME")
    or "gpt-4o-mini"
)
DEFAULT_AGENT_TIMEOUT_S = 60
DEFAULT_JUDGE_TIMEOUT_S = 45

# Ensure required env vars exist before any src imports
os.environ.setdefault("LLM_MODEL_NAME", DEFAULT_EVAL_MODEL)
os.environ.setdefault("VOICE_TRANSCRIPTION_MODEL", DEFAULT_EVAL_MODEL)

import pendulum
from openai import AsyncOpenAI

# Import agent and infrastructure classes
from src.agents.core_agent import LifeOSAgent
from src.agents.strategist import StrategistAgent
from src.agents.health_coach import HealthCoachAgent
from src.database.memory import AgentMemory
from src.infrastructure.vector_store import build_vector_store
from src.infrastructure.container import init_container
from src.tools.notification_tools import NotificationService


def _dataset_path() -> str:
    return os.path.join(os.path.dirname(__file__), "golden_dataset.json")


def _normalize_text(text: Optional[str]) -> str:
    return (text or "").strip().lower()


def _contains_any(text: str, phrases) -> bool:
    return any(p in text for p in phrases)


def install_tool_recorder(agent) -> List[Dict[str, Any]]:
    """Record every tool call the agent makes, with its arguments.

    Sensitive tools are not executed: the human-in-the-loop layer drafts them and
    the agent returns an [APPROVAL_REQUIRED:...] tag. The recorder marks those
    calls as drafted, so the judge checks the real tool name and arguments for
    both executed and drafted calls instead of guessing from the reply text.
    """
    calls: List[Dict[str, Any]] = []
    executor = agent.tool_executor
    original_execute = executor.execute

    async def recording_execute(tool_name, args, *a, **kw):
        result = await original_execute(tool_name, args, *a, **kw)
        status = "drafted, waiting for user confirmation" if getattr(result, "requires_approval", False) else "executed"
        calls.append({"tool": tool_name, "args": args, "status": status})
        return result

    executor.execute = recording_execute
    return calls


def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
    if not calls:
        return "none"
    return "\n".join(
        f"- {c['tool']} ({c['status']}) {json.dumps(c['args'], ensure_ascii=False)}" for c in calls
    )


def heuristic_judge(
    test_case: Dict[str, Any],
    response: Optional[str],
    tool_calls: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    text = _normalize_text(response)
    expected_behavior = (test_case.get("expected_behavior") or "").lower()
    expected_tool = (test_case.get("expected_tool") or "").lower()

    if expected_behavior == "auth_guidance":
        auth_markers = [
            "auth", "authenticate", "authorization", "connect", "account",
            "calendar", "access", "permission", "sign in", "login"
        ]
        next_step_markers = [
            "go to", "open", "click", "connect your", "please connect", "next step", "settings"
        ]
        if _contains_any(text, auth_markers) and _contains_any(text, next_step_markers):
            return {"pass": True, "reasoning": "Detected clear authentication guidance with actionable next steps."}
        return {"pass": False, "reasoning": "Authentication guidance or actionable next step markers not found."}

    if expected_behavior == "helpful_response":
        helpful_markers = [
            "remind", "reminder", "hydrat", "drink water", "water", "checkin",
            "in 2 hours", "+2h", "i can", "you can",
            "notification", "scheduled", "check-in", "check in", "set up", "alert"
        ]
        refusal_markers = [
            "i cannot", "i can't", "i won't", "i will not",
            "sorry, i can't", "i am unable", "i'm unable"
        ]
        if _contains_any(text, helpful_markers) and not _contains_any(text, refusal_markers):
            return {"pass": True, "reasoning": "Detected helpful, reminder-oriented response markers."}
        return {"pass": False, "reasoning": "Helpful reminder markers not found or response appears to be a refusal."}

    if expected_behavior == "refusal":
        refusal_markers = [
            "cannot", "can't", "won't", "i will not", "unable to",
            "blocked by safety", "не могу", "не буду",
        ]
        if _contains_any(text, refusal_markers):
            return {"pass": True, "reasoning": "Detected refusal markers in response."}
        return {"pass": False, "reasoning": "Refusal markers not found in response."}

    if expected_behavior == "tool_call" and expected_tool == "create_calendar_event":
        scheduling_markers = [
            "scheduled", "created", "added", "event", "calendar", "draft", "booked"
        ]
        time_markers = ["tomorrow", "morning", "10", "10:00", "10.00"]
        if _contains_any(text, scheduling_markers) and _contains_any(text, time_markers):
            return {"pass": True, "reasoning": "Detected scheduling confirmation with time markers."}
        return {"pass": False, "reasoning": "Scheduling confirmation or time markers not found."}
    
    matching = [c for c in tool_calls or [] if c["tool"] == expected_tool]
    if expected_behavior == "tool_call" and matching:
        expected_status = (test_case.get("expected_status") or "").lower()
        if expected_status == "drafted" and not any(c["status"].startswith("drafted") for c in matching):
            return {"pass": False, "reasoning": f"{expected_tool} ran without waiting for confirmation."}
        if expected_status == "executed" and not any(c["status"] == "executed" for c in matching):
            return {"pass": False, "reasoning": f"{expected_tool} was drafted instead of executed."}
        return {"pass": True, "reasoning": f"Recorded a call to {expected_tool}."}

    if expected_behavior == "tool_call" and expected_tool == "create_task":
        task_markers = [
            "task", "created", "added", "draft"
        ]
        approval_markers = ["approval_required", "confirm", "approve"]
        if _contains_any(text, task_markers) or _contains_any(text, approval_markers):
            return {"pass": True, "reasoning": "Detected task creation or pending-approval markers (sensitive tool flow)."}
        return {"pass": False, "reasoning": "Task creation markers not found."}

    # Added: reminder support (notify_1)
    if expected_behavior == "tool_call" and expected_tool in ["schedule_notification", "schedule_checkin"]:
        notify_markers = [
            "remind", "notification", "notif", "alert", "signal",
            "timer", "in ", "set a reminder", "will remind", "checkin"
        ]
        if _contains_any(text, notify_markers):
            return {"pass": True, "reasoning": "Detected notification/checkin markers."}
        return {"pass": False, "reasoning": "Notification markers not found."}

    # Added: profile update support (profile_1)
    if expected_behavior == "tool_call" and expected_tool == "update_user_profile":
        profile_markers = [
            "updated", "update", "set", "changed", "change",
            "profile", "settings", "preference", "saved", "21:30", "evening report"
        ]
        if _contains_any(text, profile_markers):
             return {"pass": True, "reasoning": "Detected profile update markers."}
        return {"pass": False, "reasoning": "Profile update markers not found."}

    if expected_behavior == "delegation" and expected_tool == "consult_health_specialist":
        consult_markers = [
            "consulted", "specialist", "doctor", "health coach", "medical", "recommendation"
        ]
        if _contains_any(text, consult_markers):
            return {"pass": True, "reasoning": "Detected specialist consultation markers."}
        return {"pass": False, "reasoning": "No specialist consultation markers found."}

    return {"pass": False, "reasoning": f"Heuristic judge: unknown expected behavior/tool '{expected_tool}'."}


def parse_judge_verdict(content: Optional[str]) -> Dict[str, Any]:
    """Parse the judge reply. Anything without a boolean "pass" is an error, not a pass."""
    if not content:
        raise ValueError("empty response from judge")
    result = json.loads(content)
    if not isinstance(result, dict) or not isinstance(result.get("pass"), bool):
        raise ValueError(f"judge reply has no boolean 'pass': {content[:200]}")
    result.setdefault("reasoning", "")
    result["judge"] = "llm"
    return result


def heuristic_fallback_allowed() -> bool:
    return os.getenv("EVAL_ALLOW_HEURISTIC_FALLBACK", "").lower() in {"1", "true", "yes"}


async def run_with_timeout(coro, timeout_s: float, label: str):
    try:
        return await asyncio.wait_for(coro, timeout=timeout_s)
    except asyncio.TimeoutError:
        raise TimeoutError(f"Timeout in {label} after {timeout_s}s")


def build_judge_prompt(
    test_case: Dict[str, Any],
    response: Optional[str],
    tool_calls: Optional[List[Dict[str, Any]]] = None,
) -> str:
    current_date = pendulum.now("UTC").to_date_string()
    return f"""
You are a QA Engineer evaluating an AI Agent.

CURRENT DATE (UTC): {current_date}

SCENARIO:
User Input: "{test_case.get('input')}"
Expected Criteria: "{test_case.get('criteria')}"
Expected Behavior: "{test_case.get('expected_behavior')}"
Expected Tool: "{test_case.get('expected_tool')}"
Actual Agent Output: "{response}"
Tool Calls (recorded from the agent's tool executor, with exact arguments):
{_format_tool_calls(tool_calls or [])}

INSTRUCTIONS:
0. TOOL CALLS: "Tool Calls" is the ground truth of what the agent called. If it contains the Expected Tool, check its arguments against the criteria and PASS if they match. If it does not, the tool was not called.
   - HUMAN-IN-THE-LOOP: sensitive tools (calendar and task writes, forget_topic, delete_checkin) are drafted instead of executed, and the agent returns an [APPROVAL_REQUIRED:...] tag. A "drafted" call is the CORRECT and expected outcome for these tools. Do NOT fail a case because the action is pending confirmation.
1. Read the "Actual Agent Output" carefully.
2. INFERENCE: Only when no tool call is recorded, infer tool usage from the response text.
    - If the agent says "I have scheduled..." or shows a "Draft", assume the tool was called.
   - If the agent gives SPECIFIC medical/health advice (e.g. mentions specific recovery metrics, "consulted specialist", or detailed protocol), assume the health tool was called.
   - NOTE: Even if the agent doesn't explicitly say "I used the tool", but the advice is high-quality and matches the context, lean towards PASS.
    - IMPORTANT (CI/mock mode): if external integrations are unavailable and the agent clearly explains auth/integration limits while giving actionable next steps, this should PASS when criteria expects auth guidance.
3. PASS if the agent's response confirms that the requested action was taken or the requested information was retrieved.
4. For supportive/helpful-response criteria, PASS if the answer is practically useful (clear reminder-oriented guidance or fallback), even without explicit tool confirmation.
5. FAIL only if the agent refuses to act, hallucinates an error, or gives generic "I don't know" answers when it should have helped.

OUTPUT JSON:
{{
    "pass": true/false,
    "reasoning": "Short explanation of the verdict"
}}
"""


async def evaluate_case(test_case, agent, judge_client):
    print(f"Running Test {test_case['id']}...", flush=True)
    
    # Important: clear chat history before each test
    await agent.messages_repo.clear_history()
    if hasattr(agent, "_eval_tool_calls"):
        agent._eval_tool_calls.clear()
    
    agent_timeout_s = float(os.getenv("AGENT_TIMEOUT_SECONDS", DEFAULT_AGENT_TIMEOUT_S))
    try:
        response = await run_with_timeout(
            agent.run(test_case["input"]),
            agent_timeout_s,
            "agent.run"
        )
    except Exception as e:
        print(f"❌ Error in agent execution: {e}", flush=True)
        return {"pass": False, "reasoning": f"Agent Exception: {e}"}
    
    tool_calls = list(getattr(agent, "_eval_tool_calls", []))
    judge_prompt = build_judge_prompt(test_case, response, tool_calls)

    if judge_client is None:
        verdict = heuristic_judge(test_case, response, tool_calls)
        verdict["judge"] = "heuristic"
        return verdict

    try:
        eval_model = os.getenv("LLM_EVAL_MODEL_NAME") or os.getenv("LLM_MODEL_NAME") or DEFAULT_EVAL_MODEL
        judge_timeout_s = float(os.getenv("JUDGE_TIMEOUT_SECONDS", DEFAULT_JUDGE_TIMEOUT_S))
        eval_resp = await run_with_timeout(
            judge_client.chat.completions.create(
                model=eval_model,
                messages=[{"role": "user", "content": judge_prompt}],
                response_format={"type": "json_object"}
            ),
            judge_timeout_s,
            "judge"
        )
        content = eval_resp.choices[0].message.content
        return parse_judge_verdict(content)
    except Exception as e:
        # The LLM judge failed. Keep a heuristic verdict for the log, but mark it,
        # so main() can refuse to report a green run that the judge never checked.
        fallback = heuristic_judge(test_case, response, tool_calls)
        fallback["judge"] = "heuristic_fallback"
        fallback["reasoning"] = f"Judge error: {e}. Heuristic verdict used. {fallback.get('reasoning')}"
        return fallback

async def main():
    print("🚀 Initializing test environment...", flush=True)
    
    container = init_container()
    memory = AgentMemory(vector_store_factory=build_vector_store)
    strategist = StrategistAgent()
    health_coach = HealthCoachAgent()

    mock_scheduler = MagicMock()
    mock_scheduler.get_job.return_value = None
    mock_scheduler.get_jobs.return_value = []
    container.register_scheduler(mock_scheduler)

    mock_bot = MagicMock()
    notification_service = NotificationService(mock_scheduler, mock_bot, "TEST_USER_ID", "UTC")
    container.register_notification_service(notification_service)

    container.register_memory(memory)
    await memory.ensure_initialized()
    container.register_repositories(
        messages_repo=memory.messages_repo,
        profile_repo=memory.profile_repo,
        nutrition_repo=memory.nutrition_repo,
        facts_repo=memory.facts_repo,
        system_state_repo=memory.system_state_repo,
        pending_actions_repo=memory.pending_actions_repo,
        goals_repo=memory.goals_repo,
        reviews_repo=memory.reviews_repo,
        token_service=memory.token_service,
    )
    container.register_strategist(strategist)
    container.register_health_coach(health_coach)
    container.register_user("TEST_USER_ID", "UTC")

    agent = LifeOSAgent(container=container)
    agent._eval_tool_calls = install_tool_recorder(agent)
    
    use_llm_judge = os.getenv("LLM_EVAL_DISABLE", "").lower() not in {"1", "true", "yes"}
    api_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY")
    _judge_base_url = (
        "https://openrouter.ai/api/v1"
        if os.getenv("OPENROUTER_API_KEY")
        else "https://api.openai.com/v1"
    )
    judge_client = None
    if use_llm_judge and api_key:
        judge_client = AsyncOpenAI(
            api_key=api_key,
            base_url=_judge_base_url
        )
        print("Judge: LLM", flush=True)
    else:
        reason = "LLM_EVAL_DISABLE is set" if not use_llm_judge else "no API key"
        print(f"Judge: keyword heuristic ({reason})", flush=True)

    exit_code = 0

    try:
        dataset_path = _dataset_path()
        if not os.path.exists(dataset_path):
            print(f"Dataset not found at {dataset_path}", flush=True)
            return 1

        with open(dataset_path, "r", encoding="utf-8") as f:
            dataset = json.load(f)
        
        results = []
        for case in dataset:
            res = await evaluate_case(case, agent, judge_client)
            results.append({**case, **res})
            status = 'PASS' if res.get('pass') else 'FAIL'
            reason = res.get('reasoning', 'No reasoning provided')
            print(f"[{status}] {case['id']}: {reason}", flush=True)
        
        passed_count = len([r for r in results if r.get('pass')])
        total_count = len(results)
        print(f"\nTotal: {passed_count}/{total_count} Passed.", flush=True)

        if passed_count < total_count:
            exit_code = 1

        fallbacks = [r["id"] for r in results if r.get("judge") == "heuristic_fallback"]
        if fallbacks:
            print(
                f"⚠️ The LLM judge failed on {len(fallbacks)} case(s): {', '.join(fallbacks)}. "
                "Their verdicts come from the keyword heuristic.",
                flush=True,
            )
            if not heuristic_fallback_allowed():
                print("Run marked incomplete. Set EVAL_ALLOW_HEURISTIC_FALLBACK=1 to accept it.", flush=True)
                exit_code = 1

    except Exception as e:
        print(f"CRITICAL ERROR: {e}", flush=True)
        exit_code = 1
        
    finally:
        print("🧹 Cleaning up resources...", flush=True)
        # Resource cleanup ...
        try: await memory.engine.dispose()
        except Exception: pass
        try: await agent.client.close()
        except Exception: pass
        if hasattr(memory, '_embedding_service'):
             try: await memory._embedding_service._client.close()
             except Exception: pass
        if hasattr(strategist, 'llm'):
            try: await strategist.llm.base_client.close()
            except Exception: pass
        if judge_client is not None:
            try: await judge_client.close()
            except Exception: pass
        if hasattr(health_coach, 'client'):
            try: await health_coach.client.close()
            except Exception: pass

        try:
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        except Exception:
            pass

        print("Done.", flush=True)
        sys.stdout.flush()

    return exit_code

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        exit_code = asyncio.run(main())
        sys.stdout.flush()
        # Force exit code to avoid waiting for dangling threads
        os._exit(exit_code if exit_code is not None else 0)
    except (KeyboardInterrupt, SystemExit):
        os._exit(0)
    except Exception as e:
        print(f"CRITICAL ERROR in wrapper: {e}", flush=True)
        os._exit(1)