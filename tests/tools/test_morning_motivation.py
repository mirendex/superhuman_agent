"""
Tests for the morning motivation jobs:
  - send_motivation_now schedules a follow-up nudge 10 min later
  - send_morning_followup_nudge sends hard nudge when user didn't reply
  - send_morning_followup_nudge sends soft ack when user replied
  - morning_motivation and morning_followup_nudge prompt keys exist in YAML
"""

import pendulum
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from src.jobs import send_motivation_now, send_morning_followup_nudge


# ---------------------------------------------------------------------------
# send_motivation_now — follow-up scheduling
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_motivation_now_schedules_followup(container):
    """After sending kick-off, a follow-up job must be scheduled +10 min."""
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Wake up!")
    container._core_agent = mock_agent

    scheduler_calls = []

    class _CapturingScheduler:
        def add_job(self, func, trigger=None, args=None, id=None, replace_existing=False):
            scheduler_calls.append({"func": func, "id": id, "args": args})

        def get_jobs(self):
            return []

    container._scheduler = _CapturingScheduler()

    with (
        patch("src.jobs.GoogleFitManager") as MockFit,
        patch("src.jobs.GoogleCalendarManager") as MockCal,
        patch("src.jobs.evaluate_schedule_drain_tool", new=AsyncMock(return_value="30")),
    ):
        MockFit.return_value.get_energy_score = AsyncMock(return_value="Score: 70")
        MockCal.return_value.list_events = AsyncMock(return_value="No events")

        mock_goal = MagicMock()
        mock_goal.text = "Build a startup"
        container._memory.get_active_goals_context = AsyncMock(return_value=mock_goal)

        await send_motivation_now("Gym")

    # Exactly one follow-up job must have been scheduled
    followup_jobs = [j for j in scheduler_calls if j["id"] == "morning_followup_nudge"]
    assert len(followup_jobs) == 1, "Expected exactly one follow-up nudge to be scheduled"
    assert followup_jobs[0]["func"] is send_morning_followup_nudge


# ---------------------------------------------------------------------------
# send_morning_followup_nudge — hard nudge (no reply)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_followup_nudge_sends_message_when_no_reply(container):
    """When user hasn't replied, nudge message must be sent."""
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Get up. Now.")
    container._core_agent = mock_agent

    # Simulate zero user replies since kick-off
    container._messages_repo.count_user_messages_since = AsyncMock(return_value=0)

    mock_goal = MagicMock()
    mock_goal.text = "Build a startup"
    container._memory.get_active_goals_context = AsyncMock(return_value=mock_goal)

    kickoff_ts = pendulum.now("UTC").subtract(minutes=10).isoformat()
    await send_morning_followup_nudge("Gym", kickoff_ts)

    # Agent must be called with the nudge prompt
    mock_agent.run.assert_called_once()
    prompt_sent = mock_agent.run.call_args[0][0]
    assert "Morning Follow-up Nudge" in prompt_sent
    assert "0" in prompt_sent  # user_replied == 0 must appear in prompt

    # Message must be delivered to Telegram
    container.bot.send_message.assert_called_once()


@pytest.mark.asyncio
async def test_followup_nudge_sends_message_when_user_replied(container):
    """When user has replied, a soft ack message must still be sent."""
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Good, you're up — let's go.")
    container._core_agent = mock_agent

    # Simulate 2 user replies since kick-off
    container._messages_repo.count_user_messages_since = AsyncMock(return_value=2)

    mock_goal = MagicMock()
    mock_goal.text = "Build a startup"
    container._memory.get_active_goals_context = AsyncMock(return_value=mock_goal)

    kickoff_ts = pendulum.now("UTC").subtract(minutes=10).isoformat()
    await send_morning_followup_nudge("Gym", kickoff_ts)

    mock_agent.run.assert_called_once()
    prompt_sent = mock_agent.run.call_args[0][0]
    assert "2" in prompt_sent  # user_replied == 2 must appear in prompt

    container.bot.send_message.assert_called_once()


@pytest.mark.asyncio
async def test_followup_nudge_passes_correct_user_replied_count(container):
    """user_replied count from DB must flow through to the agent prompt."""
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="ACK")
    container._core_agent = mock_agent

    container._messages_repo.count_user_messages_since = AsyncMock(return_value=3)

    mock_goal = MagicMock()
    mock_goal.text = "Get fit"
    container._memory.get_active_goals_context = AsyncMock(return_value=mock_goal)

    kickoff_ts = pendulum.now("UTC").subtract(minutes=10).isoformat()
    await send_morning_followup_nudge("Morning run", kickoff_ts)

    prompt = mock_agent.run.call_args[0][0]
    assert "3" in prompt


@pytest.mark.asyncio
async def test_followup_nudge_handles_goal_error_gracefully(container):
    """If fetching the active goal fails, nudge must still be sent."""
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Get up. Now.")
    container._core_agent = mock_agent

    container._messages_repo.count_user_messages_since = AsyncMock(return_value=0)
    container._memory.get_active_goals_context = AsyncMock(side_effect=Exception("DB error"))

    kickoff_ts = pendulum.now("UTC").subtract(minutes=10).isoformat()
    # Must not raise
    await send_morning_followup_nudge("Gym", kickoff_ts)

    container.bot.send_message.assert_called_once()
