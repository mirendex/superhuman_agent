import pytest
from unittest.mock import AsyncMock
from src.tools.executor import ToolExecutor

@pytest.mark.asyncio
async def test_sensitive_tool_requires_approval(container):
    # Setup
    executor = ToolExecutor()
    container.pending_actions_repo.save_action = AsyncMock(return_value=123)
    
    # Mocking the actual tool implementation to assume it's "delete_task"
    # We patch the internal _tools dict for the test
    mock_delete_tool = AsyncMock(return_value="Draft Delete")
    executor._tools["delete_task"] = mock_delete_tool
    
    # Act: Call without bypass_safety
    result = await executor.execute("delete_task", {"task_id": "1"}, bypass_safety=False)
    
    # Assert
    assert result.requires_approval is True
    assert result.approval_id == 123
    # Verify it called tool with dry_run=True
    mock_delete_tool.assert_called_with({"task_id": "1"}, dry_run=True)

@pytest.mark.asyncio
async def test_safe_tool_executes_directly(container):
    executor = ToolExecutor()
    
    mock_list_tool = AsyncMock(return_value="List of tasks")
    executor._tools["list_tasks"] = mock_list_tool
    
    result = await executor.execute("list_tasks", {})
    
    assert result.requires_approval is False
    assert result.result == "List of tasks"
    mock_list_tool.assert_called_with({})