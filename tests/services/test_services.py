import pytest
from unittest.mock import AsyncMock, MagicMock
from src.services.profile_service import UserProfileService
from src.services.action_service import execute_action, PendingActionData
from src.services.token_service import TokenService

# --- Profile Service ---

@pytest.mark.asyncio
async def test_profile_parsing():
    mock_repo = AsyncMock()
    service = UserProfileService(mock_repo)
    
    text = "User mentioned weight 70kg and height 175 cm."
    updates = await service.sync_profile_from_text(text)
    
    assert updates["weight"] == 70.0
    assert updates["height"] == 175
    mock_repo.update_profile_fields.assert_called_once()

# --- Action Service ---

@pytest.mark.asyncio
async def test_execute_action_flow():
    mock_repo = AsyncMock()
    mock_agent = MagicMock()
    mock_agent.tool_executor.execute = AsyncMock(return_value=MagicMock(result="Success"))
    
    action = PendingActionData(
        id=10, user_id="u1", batch_id=None,
        tool_name="test_tool", tool_args={"x": 1}, preview_text="Run"
    )
    
    result = await execute_action(mock_agent, mock_repo, action)
    
    assert result.tool_output == "Success"
    mock_agent.tool_executor.execute.assert_called_with("test_tool", {"x": 1}, bypass_safety=True)
    mock_repo.delete_action.assert_called_with(10)

# --- Token Service ---

def test_token_counting():
    # Requires tiktoken installed, or mock it if needed
    service = TokenService()
    count = service.count_tokens("Hello world")
    assert count > 0
    assert service.count_tokens("") == 0