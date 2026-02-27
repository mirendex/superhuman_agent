"""
Tests for MessagesRepository.count_user_messages_since (morning nudge feature).
"""

from datetime import datetime, timezone, timedelta

import pytest
import pytest_asyncio

from src.database.memory import AgentMemory
from src.protocols import EmbeddingProtocol


class _FakeEmbedding(EmbeddingProtocol):
    async def get_embedding(self, text: str, use_cache: bool = True):
        return [0.1, 0.2, 0.3]


@pytest_asyncio.fixture()
async def messages_repo(tmp_path):
    mem = AgentMemory(
        db_path=str(tmp_path / "test.db"),
        use_chroma=False,
        embedding_service=_FakeEmbedding(),
    )
    await mem.ensure_initialized()
    return mem.messages_repo


# ---------------------------------------------------------------------------
# count_user_messages_since
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_count_zero_when_no_messages(messages_repo):
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    count = await messages_repo.count_user_messages_since(since)
    assert count == 0


@pytest.mark.asyncio
async def test_count_only_user_role(messages_repo):
    """assistant messages must not be counted."""
    await messages_repo.add_message({"role": "user", "content": "hello"})
    await messages_repo.add_message({"role": "assistant", "content": "hi"})

    since = datetime(2020, 1, 1, tzinfo=timezone.utc)
    count = await messages_repo.count_user_messages_since(since)
    assert count == 1


@pytest.mark.asyncio
async def test_count_respects_since_boundary(messages_repo):
    """Messages added before `since` must not be counted."""
    await messages_repo.add_message({"role": "user", "content": "early message"})

    # Set `since` to a moment in the far future so the existing message is excluded
    future = datetime(2099, 1, 1, tzinfo=timezone.utc)
    count = await messages_repo.count_user_messages_since(future)
    assert count == 0


@pytest.mark.asyncio
async def test_count_multiple_user_messages(messages_repo):
    """All user messages after `since` should be counted."""
    since = datetime(2020, 1, 1, tzinfo=timezone.utc)

    await messages_repo.add_message({"role": "user", "content": "msg 1"})
    await messages_repo.add_message({"role": "user", "content": "msg 2"})
    await messages_repo.add_message({"role": "assistant", "content": "reply"})
    await messages_repo.add_message({"role": "user", "content": "msg 3"})

    count = await messages_repo.count_user_messages_since(since)
    assert count == 3


@pytest.mark.asyncio
async def test_count_after_clear_history(messages_repo):
    """After history is cleared count must return 0."""
    await messages_repo.add_message({"role": "user", "content": "hello"})
    await messages_repo.clear_history()

    since = datetime(2020, 1, 1, tzinfo=timezone.utc)
    count = await messages_repo.count_user_messages_since(since)
    assert count == 0
