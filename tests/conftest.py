import os
import pytest
import pytest_asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock

# Ensure required env vars exist before any src imports
os.environ.setdefault("LLM_MODEL_NAME", "test/model")
os.environ.setdefault("VOICE_TRANSCRIPTION_MODEL", "test/model")
os.environ.setdefault("OPENROUTER_API_KEY", "DUMMY_TEST_KEY")
os.environ.setdefault("OPENAI_API_KEY", "DUMMY_TEST_KEY")

# Add src to path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.database.core import create_engine_and_session, init_db
from src.infrastructure.container import ServiceContainer, set_container
from src.database.memory import AgentMemory
from src.protocols import EmbeddingProtocol

# --- Mocks ---

class MockEmbeddingService(EmbeddingProtocol):
    """Fake embedding service returning constant vectors."""
    async def get_embedding(self, text: str, use_cache: bool = True):
        # Return a dummy 3-float vector
        return [0.1, 0.2, 0.3]

class MockScheduler(MagicMock):
    """Mocks APScheduler."""
    def add_job(self, *args, **kwargs):
        pass
    def get_jobs(self):
        return []

# --- Fixtures ---

@pytest_asyncio.fixture
async def db_session(tmp_path):
    """Creates an isolated SQLite database for testing."""
    db_path = tmp_path / "test.db"
    engine, session_maker = create_engine_and_session(str(db_path))
    
    # Initialize schema
    await init_db(engine)
    
    yield session_maker
    
    await engine.dispose()

@pytest_asyncio.fixture
async def memory(db_session, tmp_path):
    """Creates a fully initialized AgentMemory."""
    mem = AgentMemory(
        session_maker=db_session,
        # We don't strictly need engine here if session_maker is passed, 
        # but the constructor might require it based on implementation
        engine=MagicMock(), 
        embedding_service=MockEmbeddingService(),
        use_chroma=False # Force SQLite vector search
    )
    await mem.ensure_initialized()
    return mem

@pytest_asyncio.fixture
async def container(memory):
    """Sets up the DI Container with mocks."""
    c = ServiceContainer()
    c.register_memory(memory)
    c.register_repositories(
        messages_repo=memory.messages_repo,
        profile_repo=memory.profile_repo,
        nutrition_repo=memory.nutrition_repo,
        facts_repo=memory.facts_repo,
        system_state_repo=memory.system_state_repo,
        pending_actions_repo=memory.pending_actions_repo,
        goals_repo=memory.goals_repo,
        reviews_repo=memory.reviews_repo,
        checkins_repo=memory.checkins_repo,
        energy_state_repo=memory.energy_state_repo,
        token_service=memory.token_service
    )
    
    # Mock Bot
    mock_bot = AsyncMock()
    mock_bot.send_message = AsyncMock(return_value=MagicMock())
    c.register_bot(mock_bot)
    
    # Mock Scheduler
    c.register_scheduler(MockScheduler())
    
    # Register User
    c.register_user("123456789", "UTC")
    
    # Mock Agents (Lazy loaded usually, but we register mocks here)
    c.register_health_coach(AsyncMock())
    c.register_strategist(AsyncMock())
    
    # Mock Auth
    mock_auth = MagicMock()
    mock_auth.needs_authorization.return_value = False
    c.register_auth_service(mock_auth)
    
    set_container(c)
    return c