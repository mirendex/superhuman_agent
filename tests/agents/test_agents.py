import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from src.agents.core_agent import LifeOSAgent

@pytest.mark.asyncio
async def test_agent_initialization(container):
    # Should init without error given a valid container
    agent = LifeOSAgent(container)
    assert agent is not None

@pytest.mark.asyncio
async def test_agent_intent_classification(container):
    agent = LifeOSAgent(container)
    
    # Mock LLM response for intent classification
    mock_response = MagicMock()
    mock_response.choices[0].message.content = '{"intent": "CALENDAR"}'
    
    agent._safe_api_call = AsyncMock(return_value=mock_response)
    
    intent = await agent._classify_intent("Schedule a meeting")
    assert intent == "CALENDAR"

@pytest.mark.asyncio
async def test_agent_run_saves_message(container):
    agent = LifeOSAgent(container)
    
    # Mock internals to avoid actual LLM calls
    agent._classify_intent = AsyncMock(return_value="CHAT")
    agent._handle_chat_mode = AsyncMock(return_value="Response")
    agent._check_compression_needed = AsyncMock()
    
    await agent.run("Hello")
    
    # Verify user message saved to DB
    history = await container.messages_repo.get_recent_history(1, include_time_labels=False)
    assert history[0]["role"] == "user"
    assert history[0]["content"] == "Hello"