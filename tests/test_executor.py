import pytest
from unittest.mock import AsyncMock, MagicMock
from src.tools.executor import ToolExecutor, ToolExecutionResult
from src.infrastructure.container import init_container

@pytest.fixture
def mock_container():
    """Sets up the DI container with mocks."""
    container = init_container()
    container.pending_actions_repo = AsyncMock()
    container.user_id = "test_user"
    container.auth_service = MagicMock()
    container.auth_service.needs_authorization.return_value = False
    return container

@pytest.mark.asyncio
async def test_executor_normal_tool(mock_container):
    executor = ToolExecutor()
    
    # Mocking a safe tool
    # We patch the internal dictionary to avoid calling real Google APIs
    mock_func = AsyncMock(return_value="Event List")
    executor._tools["list_calendar_events"] = mock_func
    
    result = await executor.execute("list_calendar_events", {"date": "2024-01-01"})
    
    assert str(result) == "Event List"
    mock_func.assert_called_once()

@pytest.mark.asyncio
async def test_executor_sensitive_tool_interception(mock_container):
    executor = ToolExecutor()
    
    # Mock a sensitive tool (e.g., delete_task)
    # It should NOT be called directly, but draft mode should be called
    mock_tool = AsyncMock(return_value="Draft Preview")
    executor._tools["delete_task"] = mock_tool
    
    # Attempt to execute without bypass_safety
    result = await executor.execute(
        "delete_task", 
        {"task_id": "123"}, 
        bypass_safety=False
    )
    
    # 1. Assert it requires approval
    assert result.requires_approval is True
    assert result.approval_id is not None
    
    # 2. Assert drafted in DB
    mock_container.pending_actions_repo.save_action.assert_called_once()
    
    # 3. Assert tool was called with dry_run=True
    mock_tool.assert_called_with({"task_id": "123"}, dry_run=True)

@pytest.mark.asyncio
async def test_executor_bypass_safety(mock_container):
    executor = ToolExecutor()
    mock_tool = AsyncMock(return_value="Deleted")
    executor._tools["delete_task"] = mock_tool
    
    # Execute WITH bypass_safety (simulating user clicked 'Confirm')
    result = await executor.execute(
        "delete_task", 
        {"task_id": "123"}, 
        bypass_safety=True
    )
    
    assert str(result) == "Deleted"
    assert result.requires_approval is False
    # Should be called normally (without dry_run kwargs or with dry_run=False depending on impl)
    # The executor logic calls func(args), so args passed directly
    mock_tool.assert_called_with({"task_id": "123"})