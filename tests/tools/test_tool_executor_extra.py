import pytest
from unittest.mock import AsyncMock, MagicMock

from src.tools.executor import ToolExecutor
from src.infrastructure.container import ServiceContainer, set_container


@pytest.fixture
def clean_container():
    container = ServiceContainer()
    set_container(container)
    return container


@pytest.mark.asyncio
async def test_execute_unknown_tool_returns_message():
    executor = ToolExecutor()
    result = await executor.execute("nope", {})
    assert "Unknown Tool" in result.result


def test_progress_message_and_known_tool():
    executor = ToolExecutor()

    message = executor.get_progress_message("list_calendar_events")
    assert message is not None
    assert executor.is_known_tool("list_calendar_events") is True
    assert executor.is_known_tool("not_a_tool") is False


def test_is_sensitive_tool():
    assert ToolExecutor.is_sensitive_tool("delete_task") is True
    assert ToolExecutor.is_sensitive_tool("list_calendar_events") is False


@pytest.mark.asyncio
async def test_google_auth_requires_authorization_with_pending(clean_container):
    auth_service = MagicMock()
    auth_service.needs_authorization.return_value = True
    auth_service.has_pending_auth.return_value = True
    clean_container.auth_service = auth_service

    executor = ToolExecutor()
    executor._tools["list_calendar_events"] = AsyncMock(return_value="ok")

    result = await executor.execute("list_calendar_events", {"date": "2026-02-07"})

    assert "Complete authorization" in result.result
    executor._tools["list_calendar_events"].assert_not_called()


@pytest.mark.asyncio
async def test_google_auth_requires_authorization_no_pending(clean_container):
    auth_service = MagicMock()
    auth_service.needs_authorization.return_value = True
    auth_service.has_pending_auth.return_value = False
    clean_container.auth_service = auth_service

    executor = ToolExecutor()
    executor._tools["list_calendar_events"] = AsyncMock(return_value="ok")

    result = await executor.execute("list_calendar_events", {"date": "2026-02-07"})

    assert "Use /auth to connect" in result.result
    executor._tools["list_calendar_events"].assert_not_called()


@pytest.mark.asyncio
async def test_log_nutrition_short_response(monkeypatch, clean_container):
    auth_service = MagicMock()
    auth_service.needs_authorization.return_value = False
    clean_container.auth_service = auth_service

    async def fake_log_nutrition(args):
        return "Logged"

    monkeypatch.setattr("src.tools.executor.log_nutrition_tool", fake_log_nutrition)

    executor = ToolExecutor()
    result = await executor.execute("log_nutrition", {"items": ["apple"]})

    assert result.result == "Logged"
    assert result.requires_short_response is True
    assert result.short_response_prompt is not None


@pytest.mark.asyncio
async def test_consult_health_specialist_without_coach():
    executor = ToolExecutor(health_coach=None)
    result = await executor.execute("consult_health_specialist", {"query": "test"})
    assert "Error executing consult_health_specialist" in result.result