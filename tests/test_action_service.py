import pytest
from unittest.mock import AsyncMock, MagicMock

from src.services.action_service import (
    load_pending_action,
    execute_action,
    cancel_pending_action,
    PendingActionData,
)


@pytest.mark.asyncio
async def test_load_pending_action_none():
    repo = AsyncMock()
    repo.get_action.return_value = None
    result = await load_pending_action(repo, 123)
    assert result is None


@pytest.mark.asyncio
async def test_load_pending_action_returns_action():
    repo = AsyncMock()
    action = PendingActionData(
        id=1,
        user_id="u1",
        batch_id=None,
        tool_name="delete_task",
        tool_args={"task_id": "1"},
        preview_text="Preview",
    )
    repo.get_action.return_value = action

    result = await load_pending_action(repo, 1)
    assert result == action


@pytest.mark.asyncio
async def test_execute_action_runs_tool_and_deletes():
    repo = AsyncMock()

    action = PendingActionData(
        id=7,
        user_id="u1",
        batch_id=None,
        tool_name="delete_task",
        tool_args={"task_id": "1"},
        preview_text="Preview",
    )

    tool_result = MagicMock()
    tool_result.result = "Deleted"

    agent = MagicMock()
    agent.tool_executor.execute = AsyncMock(return_value=tool_result)

    result = await execute_action(agent, repo, action)

    agent.tool_executor.execute.assert_called_once_with(
        "delete_task",
        {"task_id": "1"},
        bypass_safety=True,
    )
    repo.delete_action.assert_called_once_with(7)
    assert result.tool_name == "delete_task"
    assert result.tool_output == "Deleted"


@pytest.mark.asyncio
async def test_cancel_pending_action_exists():
    repo = AsyncMock()
    action = PendingActionData(
        id=2,
        user_id="u1",
        batch_id=None,
        tool_name="update_task",
        tool_args={"task_id": "1"},
        preview_text="Preview",
    )
    repo.get_action.return_value = action

    result = await cancel_pending_action(repo, 2)

    repo.delete_action.assert_called_once_with(2)
    assert result.existed is True
    assert result.tool_name == "update_task"
    assert result.preview_text == "Preview"


@pytest.mark.asyncio
async def test_cancel_pending_action_missing():
    repo = AsyncMock()
    repo.get_action.return_value = None

    result = await cancel_pending_action(repo, 999)

    repo.delete_action.assert_not_called()
    assert result.existed is False
    assert result.tool_name == "unknown"
    assert result.preview_text == ""