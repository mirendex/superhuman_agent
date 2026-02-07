import pytest
from src.database.dto import FactDTO

@pytest.mark.asyncio
async def test_user_profile_repository(memory):
    repo = memory.profile_repo
    
    # 1. Default creation
    await repo.ensure_default_profile()
    profile = await repo.get_profile()
    assert profile.height == 0
    assert profile.weight == 0.0
    
    # 2. Update fields
    await repo.update_profile_fields({"height": 180, "weight": 75.5})
    profile = await repo.get_profile()
    assert profile.height == 180
    assert profile.weight == 75.5
    
    # 3. Preferences (JSON)
    await repo.update_profile_fields({"preference_key": "theme", "preference_val": "dark"})
    pref = await repo.get_preference("theme")
    assert pref == "dark"

@pytest.mark.asyncio
async def test_facts_repository_vector_search(memory):
    repo = memory.facts_repo
    
    # 1. Save facts
    await memory.save_fact("I am allergic to peanuts", category="health")
    await memory.save_fact("I work as a Python developer", category="work")
    
    # 2. Retrieve all
    all_facts = await repo.get_all_facts_with_ids()
    assert len(all_facts) == 2
    assert "peanuts" in all_facts[0].text or "peanuts" in all_facts[1].text
    
    # 3. Vector Search (Simulated via MockEmbeddingService)
    # Since mock returns [0.1, 0.2, 0.3] for everything, it will find matches based on DB logic
    results = await repo.search_relevant_facts([0.1, 0.2, 0.3], limit=1, category_filter="health", min_score=0.0)
    assert len(results) == 1
    assert "peanuts" in results[0]

@pytest.mark.asyncio
async def test_pending_actions_repository(memory):
    repo = memory.pending_actions_repo
    
    # 1. Create Draft
    action_id = await repo.save_action(
        user_id="u1",
        tool_name="delete_calendar_event",
        args={"event_id": "evt_1"},
        preview="Delete Event X",
        batch_id="batch_1"
    )
    assert action_id is not None
    
    # 2. Get Draft
    action = await repo.get_action(action_id)
    assert action.tool_name == "delete_calendar_event"
    assert action.tool_args["event_id"] == "evt_1"
    assert action.batch_id == "batch_1"
    
    # 3. Delete Draft
    await repo.delete_action(action_id)
    assert await repo.get_action(action_id) is None

@pytest.mark.asyncio
async def test_system_state_repository(memory):
    repo = memory.system_state_repo
    
    # 1. Default
    val = await repo.get_state("non_existent", "default")
    assert val == "default"
    
    # 2. Set & Get
    await repo.set_state("planning_phase", "PHASE_1")
    val = await repo.get_state("planning_phase")
    assert val == "PHASE_1"