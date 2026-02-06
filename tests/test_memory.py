import pytest
import pytest_asyncio
from sqlalchemy import select

from src.database.memory import AgentMemory, UserFact


@pytest_asyncio.fixture()
async def memory(tmp_path, monkeypatch):
    db_path = tmp_path / "test_memory.db"
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    mem = AgentMemory(db_path=str(db_path), use_chroma=False)

    async def fake_get_embedding(text: str, use_cache: bool = True):
        if not text:
            return []
        lowered = text.lower()
        if "apple" in lowered:
            return [1.0, 0.0, 0.0]
        if "banana" in lowered:
            return [0.0, 1.0, 0.0]
        return [0.0, 0.0, 1.0]

    monkeypatch.setattr(mem, "_get_embedding", fake_get_embedding)
    yield mem


@pytest.mark.asyncio
async def test_init_defaults(memory):
    phase = await memory.get_planning_phase()
    profile = await memory.get_profile_data()

    assert phase == "IDLE"
    assert profile == {"height": 0, "weight": 0}


@pytest.mark.asyncio
async def test_pending_nutrition_roundtrip(memory):
    user_id = 123
    payload = {"calories": 420, "items": ["salad", "chicken"]}

    await memory.save_pending_nutrition(user_id, payload)
    loaded = await memory.get_pending_nutrition(user_id)
    assert loaded == payload

    popped = await memory.pop_pending_nutrition(user_id)
    assert popped == payload

    assert await memory.get_pending_nutrition(user_id) is None
    assert await memory.delete_pending_nutrition(user_id) is False


@pytest.mark.asyncio
async def test_chat_history_add_and_get(memory):
    await memory.add_message({
        "role": "user",
        "content": "Привет",
        "timestamp": "2026-02-06T10:00:00Z",
    })
    await memory.add_message({
        "role": "assistant",
        "content": "Здравствуйте!",
        "timestamp": "2026-02-06T10:01:00Z",
    })

    history = await memory.get_recent_history(limit=10)
    assert len(history) == 2

    user_msg = history[0]
    assistant_msg = history[1]

    assert "timestamp" not in user_msg
    assert "timestamp" not in assistant_msg
    assert user_msg["role"] == "user"
    assert user_msg["content"].startswith("[")
    assert assistant_msg["content"] == "Здравствуйте!"


@pytest.mark.asyncio
async def test_facts_save_search_edit_delete(memory):
    await memory.save_fact("Apple is tasty", category="general")
    await memory.save_fact("Banana is yellow", category="general")

    result = await memory.search_relevant_facts("apple", limit=5)
    assert "Apple is tasty" in result

    facts_with_ids = await memory.get_all_facts_with_ids(limit=10)
    assert "Apple is tasty" in facts_with_ids

    # edit the first fact
    await memory._ensure_initialized()
    async with memory.async_session() as s:
        result = await s.execute(select(UserFact).order_by(UserFact.id.asc()))
        first_fact = result.scalars().first()
        assert first_fact is not None
        first_fact_id = first_fact.id

    report = await memory.edit_fact(first_fact_id, "Apple is green")
    assert "Apple is green" in report

    delete_report = await memory.delete_fact(first_fact_id)
    assert "Факт удален" in delete_report


@pytest.mark.asyncio
async def test_get_temp_fact(memory):
    await memory.save_fact("TEMP_HIERARCHY: v1", category="planning_temp")
    await memory.save_fact("TEMP_ROADMAP: v2", category="planning_temp")

    fact = await memory.get_temp_fact("TEMP_HIERARCHY")
    assert fact.startswith("TEMP_HIERARCHY")


@pytest.mark.asyncio
async def test_preferences_and_profile_updates(memory):
    await memory.update_profile({"height": 180, "weight": 75})
    profile = await memory.get_profile_data()
    assert profile == {"height": 180, "weight": 75}

    await memory.update_profile({"preference_key": "timezone", "preference_val": "UTC"})
    pref = await memory.get_preference("timezone")
    assert pref == "UTC"
    assert await memory.get_preference("missing", default="n/a") == "n/a"


@pytest.mark.asyncio
async def test_count_history_tokens(memory):
    await memory.add_message({"role": "user", "content": "Hello"})
    await memory.add_message({"role": "assistant", "content": "Hi"})

    total = await memory.count_history_tokens()
    assert total > 0


@pytest.mark.asyncio
async def test_pending_actions_roundtrip(memory):
    action_id = await memory.save_pending_action(
        user_id="42",
        tool_name="calendar.create_event",
        args={"title": "Meet"},
        preview="Preview",
    )

    action = await memory.get_pending_action(action_id)
    assert action is not None
    assert action.user_id == "42"
    assert action.tool_name == "calendar.create_event"

    await memory.delete_pending_action(action_id)
    deleted = await memory.get_pending_action(action_id)
    assert deleted is None


@pytest.mark.asyncio
async def test_goals_and_reviews(memory):
    roadmap = {"goal_name": "Run Marathon", "phases": [{"phase_name": "Base"}]}
    await memory.save_goal("Run Marathon", roadmap)

    active = await memory.get_active_goal_json()
    assert active is not None
    assert active["goal_name"] == "Run Marathon"

    updated = await memory.update_active_goal_roadmap({"goal_name": "Run Marathon", "phases": []})
    assert updated is True

    context = await memory.get_active_goals_context()
    assert "Run Marathon" in context

    await memory.save_weekly_review("2026-02-01", "2026-02-07", "Focus", 80, "Summary", "Wins", "Blockers")
    month_reviews = await memory.get_month_reviews()
    assert "2026-02-01" in month_reviews


@pytest.mark.asyncio
async def test_delete_facts_by_topic_and_cleanup(memory):
    await memory.save_fact("Apple is tasty", category="general")
    await memory.save_fact("Banana is yellow", category="general")
    await memory.save_fact("TEMP_HIERARCHY: v1", category="planning_temp")

    report = await memory.delete_facts_by_topic("apple", threshold=0.8)
    assert "Удалено" in report or "не найдено" in report

    cleaned = await memory._clean_planning_artifacts()
    assert cleaned >= 1
