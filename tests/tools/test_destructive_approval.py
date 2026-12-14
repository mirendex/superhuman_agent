"""forget_topic and delete_checkin delete local data that can't be restored,
so they go through the same approval step as calendar writes."""

import pytest

from src.tools.checkin_tools import delete_checkin_tool
from src.tools.executor import ToolExecutor
from src.tools.profile_tools import forget_topic_tool


@pytest.mark.asyncio
async def test_delete_checkin_dry_run_previews_and_keeps_checkin(container):
    checkin = await container.checkins_repo.add_checkin("0 9 * * *", "Ask about the day plan")

    preview = await delete_checkin_tool({"checkin_id": checkin.id}, dry_run=True)

    assert f"#{checkin.id}" in preview
    assert "Ask about the day plan" in preview
    assert await container.checkins_repo.get_checkin(checkin.id) is not None


@pytest.mark.asyncio
async def test_delete_checkin_dry_run_unknown_id(container):
    preview = await delete_checkin_tool({"checkin_id": 999}, dry_run=True)
    assert preview.startswith("⚠️")


@pytest.mark.asyncio
async def test_delete_checkin_waits_for_approval(container):
    checkin = await container.checkins_repo.add_checkin("0 9 * * *", "Morning plan")
    executor = ToolExecutor()

    result = await executor.execute("delete_checkin", {"checkin_id": checkin.id})

    assert result.requires_approval is True
    assert await container.checkins_repo.get_checkin(checkin.id) is not None

    action = await container.pending_actions_repo.get_action(result.approval_id)
    confirmed = await executor.execute(action.tool_name, action.tool_args, bypass_safety=True)

    assert "deleted" in confirmed.result
    assert await container.checkins_repo.get_checkin(checkin.id) is None


@pytest.mark.asyncio
async def test_forget_topic_waits_for_approval_and_deletes_only_previewed_facts(container, memory):
    await memory.save_fact("Plays guitar on weekends", "hobby")
    await memory.save_fact("Wants to learn guitar solos", "goal")
    executor = ToolExecutor()

    result = await executor.execute("forget_topic", {"topic": "guitar"})

    assert result.requires_approval is True
    action = await container.pending_actions_repo.get_action(result.approval_id)
    assert "Forget 2 facts" in action.preview_text
    assert len(action.tool_args["fact_ids"]) == 2

    # A fact saved after the preview must survive the confirmed delete.
    await memory.save_fact("Bought a new guitar strap", "hobby")

    confirmed = await executor.execute(action.tool_name, action.tool_args, bypass_safety=True)

    assert "Deleted 2 facts" in confirmed.result
    remaining = await memory.facts_repo.get_all_facts_with_ids()
    assert [f.text for f in remaining] == ["Bought a new guitar strap"]


@pytest.mark.asyncio
async def test_forget_topic_without_matches_is_not_drafted(container):
    executor = ToolExecutor()
    result = await executor.execute("forget_topic", {"topic": "astronomy"})

    assert result.requires_approval is False
    assert result.result.startswith("⚠️")


@pytest.mark.asyncio
async def test_forget_topic_requires_topic(container):
    assert (await forget_topic_tool({}, dry_run=True)).startswith("⚠️")
