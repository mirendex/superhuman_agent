import pytest
import pytest_asyncio
from src.infrastructure.container import init_container
from src.database.memory import AgentMemory
from src.database.core import create_engine_and_session
from src.database.models import Base
from src.services.embedding_service import OpenAIEmbeddingService

# Mock embedding service to avoid API calls
class MockEmbedding(OpenAIEmbeddingService):
    async def get_embedding(self, text, use_cache=True):
        return [0.1, 0.2, 0.3]

@pytest_asyncio.fixture
async def memory(tmp_path):
    db_path = tmp_path / "test.db"
    engine, session_maker = create_engine_and_session(str(db_path))

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    mem = AgentMemory(
        db_path=str(db_path),
        session_maker=session_maker,
        engine=engine,
        embedding_service=MockEmbedding(),
        use_chroma=False
    )
    await mem.ensure_initialized()
    yield mem
    await mem.close()

@pytest.mark.asyncio
async def test_full_repository_flow(memory):
    # 1. User Profile
    await memory.profile_repo.update_profile_fields({"height": 180, "weight": 75})
    profile = await memory.profile_repo.get_profile()
    assert profile.height == 180

    # 2. Facts
    await memory.save_fact("I like apples", category="preferences")
    facts = await memory.get_all_facts_with_ids()
    assert "I like apples" in facts.text
    
    # 3. Search (Vector search using MockEmbedding)
    # Since we use MockEmbedding, the vector is dummy, but the SQL flow runs
    results = await memory.search_relevant_facts("apples")
    assert "apples" in results.text.lower()

    # 4. Pending Actions
    action_id = await memory.pending_actions_repo.save_action(
        user_id="123",
        tool_name="test_tool",
        args={"a": 1},
        preview="Run test"
    )
    action = await memory.pending_actions_repo.get_action(action_id)
    assert action.tool_name == "test_tool"
    
    # 5. System State
    await memory.system_state_repo.set_state("planning_phase", "PHASE_1")
    state = await memory.system_state_repo.get_state("planning_phase")
    assert state == "PHASE_1"