import pytest
import pytest_asyncio

from src.database.memory import AgentMemory
from src.protocols import EmbeddingProtocol


class FakeEmbeddingService(EmbeddingProtocol):
    async def get_embedding(self, text: str, use_cache: bool = True):
        if not text:
            return []
        lowered = text.lower()
        if "apple" in lowered:
            return [1.0, 0.0, 0.0]
        if "banana" in lowered:
            return [0.0, 1.0, 0.0]
        return [0.0, 0.0, 1.0]


@pytest_asyncio.fixture()
async def memory(tmp_path, monkeypatch):
    db_path = tmp_path / "test_memory.db"
    mem = AgentMemory(db_path=str(db_path), use_chroma=False, embedding_service=FakeEmbeddingService())
    await mem.ensure_initialized()
    yield mem


@pytest.mark.asyncio
async def test_init_defaults(memory):
    phase = await memory.system_state_repo.get_state("planning_phase", "IDLE")
    profile = await memory.profile_repo.get_profile()

    assert phase == "IDLE"
    assert profile.to_dict() == {"height": 0, "weight": 0}


@pytest.mark.asyncio
async def test_pending_nutrition_roundtrip(memory):
    user_id = 123
    payload = {"calories": 420, "items": ["salad", "chicken"]}

    await memory.nutrition_repo.save_pending_nutrition(user_id, payload)
    loaded = await memory.nutrition_repo.get_pending_nutrition(user_id)
    assert loaded == payload

    popped = await memory.nutrition_repo.pop_pending_nutrition(user_id)
    assert popped == payload

    assert await memory.nutrition_repo.get_pending_nutrition(user_id) is None
    assert await memory.nutrition_repo.delete_pending_nutrition(user_id) is False


@pytest.mark.asyncio
async def test_chat_history_add_and_get(memory):
    await memory.messages_repo.add_message({
        "role": "user",
        "content": "Hello",
        "timestamp": "2026-02-06T10:00:00Z",
    })
    await memory.messages_repo.add_message({
        "role": "assistant",
        "content": "Hello there!",
        "timestamp": "2026-02-06T10:01:00Z",
    })

    history = await memory.messages_repo.get_recent_history(limit=10)
    assert len(history) == 2

    user_msg = history[0]
    assistant_msg = history[1]

    assert "timestamp" not in user_msg
    assert "timestamp" not in assistant_msg
    assert user_msg["role"] == "user"
    assert user_msg["content"].startswith("[")
    assert assistant_msg["content"] == "Hello there!"


@pytest.mark.asyncio
async def test_facts_save_search_edit_delete(memory):
    await memory.save_fact("Apple is tasty", category="general")
    await memory.save_fact("Banana is yellow", category="general")

    result = await memory.search_relevant_facts("apple", limit=5)
    assert "Apple is tasty" in result.text

    facts_with_ids = await memory.get_all_facts_with_ids(limit=10)
    assert "Apple is tasty" in facts_with_ids.text

    # edit the first fact
    first_fact = facts_with_ids.items[-1]
    first_fact_id = first_fact.id

    report = await memory.edit_fact(first_fact_id, "Apple is green")
    assert "Apple is green" in report.text

    delete_report = await memory.delete_fact(first_fact_id)
    assert "Fact deleted" in delete_report.text


@pytest.mark.asyncio
async def test_get_temp_fact(memory):
    await memory.save_fact("TEMP_HIERARCHY: v1", category="planning_temp")
    await memory.save_fact("TEMP_ROADMAP: v2", category="planning_temp")

    fact_text = await memory.facts_repo.get_temp_fact("TEMP_HIERARCHY")
    assert fact_text is not None
    assert fact_text.startswith("TEMP_HIERARCHY")


@pytest.mark.asyncio
async def test_preferences_and_profile_updates(memory):
    await memory.profile_repo.update_profile_fields({"height": 180, "weight": 75})
    profile = await memory.profile_repo.get_profile()
    assert profile.to_dict() == {"height": 180, "weight": 75}

    await memory.profile_repo.update_profile_fields({"preference_key": "timezone", "preference_val": "UTC"})
    pref = await memory.profile_repo.get_preference("timezone")
    assert pref == "UTC"
    assert await memory.profile_repo.get_preference("missing", default="n/a") == "n/a"


@pytest.mark.asyncio
async def test_count_history_tokens(memory):
    await memory.messages_repo.add_message({"role": "user", "content": "Hello"})
    await memory.messages_repo.add_message({"role": "assistant", "content": "Hi"})

    total = await memory.messages_repo.count_history_tokens(memory.token_service.count_tokens)
    assert total > 0


@pytest.mark.asyncio
async def test_pending_actions_roundtrip(memory):
    action_id = await memory.pending_actions_repo.save_action(
        user_id="42",
        tool_name="calendar.create_event",
        args={"title": "Meet"},
        preview="Preview",
    )

    action = await memory.pending_actions_repo.get_action(action_id)
    assert action is not None
    assert action.user_id == "42"
    assert action.tool_name == "calendar.create_event"

    await memory.pending_actions_repo.delete_action(action_id)
    deleted = await memory.pending_actions_repo.get_action(action_id)
    assert deleted is None


@pytest.mark.asyncio
async def test_goals_and_reviews(memory):
    roadmap = {"goal_name": "Run Marathon", "phases": [{"phase_name": "Base"}]}
    await memory.goals_repo.save_goal("Run Marathon", roadmap)

    active = await memory.goals_repo.get_active_goal()
    assert active is not None
    assert active.goal_name == "Run Marathon"

    updated = await memory.goals_repo.update_active_goal_roadmap({"goal_name": "Run Marathon", "phases": []})
    assert updated is True

    context = await memory.get_active_goals_context()
    assert "Run Marathon" in context.text

    await memory.reviews_repo.save_weekly_review(
        start="2026-02-01",
        end="2026-02-07",
        focus="Focus",
        percent=80,
        summary="Summary",
        wins="Wins",
        blockers="Blockers",
    )
    month_reviews = await memory.get_month_reviews()
    assert "2026-02-01" in month_reviews.text


@pytest.mark.asyncio
async def test_delete_facts_by_topic_and_cleanup(memory):
    await memory.save_fact("Apple is tasty", category="general")
    await memory.save_fact("Banana is yellow", category="general")
    await memory.save_fact("TEMP_HIERARCHY: v1", category="planning_temp")

    report = await memory.delete_facts_by_topic("apple", threshold=0.8)
    assert "Deleted" in report.text or "No facts found" in report.text

    cleaned = await memory.facts_repo.delete_planning_artifacts()
    assert cleaned >= 1
