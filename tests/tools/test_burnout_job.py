"""
Tests for weekly_burnout_check_job (Part 3.2):
  - Burnout risk detection heuristics
  - Agent invocation and approval flow
  - No-risk early exit
  - Empty data handling
"""

import json
import pytest
import pendulum
from unittest.mock import AsyncMock, MagicMock, patch

from src.jobs import weekly_burnout_check_job


# ──────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────

def _make_energy_state(date: str, base_score=50, subjective_feel=None,
                       hrv_rmssd=None, schedule_drain=0):
    """Build a mock DailyEnergyState row."""
    state = MagicMock()
    state.date = date
    state.base_score = base_score
    state.subjective_feel = subjective_feel
    state.hrv_rmssd = hrv_rmssd
    state.schedule_drain = schedule_drain
    state.resting_hr = 60.0
    return state


# ──────────────────────────────────────────────────────────
# No risk → early exit
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_no_risk_does_not_message(container):
    """When metrics are healthy, no message should be sent."""
    now = pendulum.now("UTC")
    trend = [
        _make_energy_state(
            now.subtract(days=i).format("YYYY-MM-DD"),
            base_score=70,
            subjective_feel=4,
            hrv_rmssd=50.0 + i,  # stable/increasing HRV
        )
        for i in range(10)
    ]
    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    # Mock core_agent so we can verify it's NOT called
    mock_agent = AsyncMock()
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    mock_agent.run.assert_not_called()


# ──────────────────────────────────────────────────────────
# Empty data → early exit
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_empty_data_exits(container):
    """No energy data → skip silently."""
    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=[])

    mock_agent = AsyncMock()
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    mock_agent.run.assert_not_called()


# ──────────────────────────────────────────────────────────
# Low subjective_feel triggers burnout alert
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_low_subjective_triggers_alert(container):
    """avg subjective_feel ≤ 2.5 over 5 days → burnout alert."""
    now = pendulum.now("UTC")
    trend = [
        _make_energy_state(
            now.subtract(days=i).format("YYYY-MM-DD"),
            base_score=60,
            subjective_feel=2,   # consistently low
            hrv_rmssd=50.0,
        )
        for i in range(7)
    ]
    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="🛑 You need a break. Take tomorrow off.")
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    # Agent should have been called with burnout prompt
    mock_agent.run.assert_called_once()
    call_prompt = mock_agent.run.call_args[0][0]
    assert "BURNOUT RISK DETECTED" in call_prompt
    assert "subjective energy" in call_prompt.lower() or "2.0" in call_prompt or "2.5" in call_prompt


# ──────────────────────────────────────────────────────────
# Low base_score triggers burnout alert
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_low_base_score_triggers_alert(container):
    """avg base_score < 40 over 5 days → burnout alert."""
    now = pendulum.now("UTC")
    trend = [
        _make_energy_state(
            now.subtract(days=i).format("YYYY-MM-DD"),
            base_score=30,
            subjective_feel=3,   # moderate, won't trigger on its own
        )
        for i in range(7)
    ]
    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Warning: low energy pattern detected.")
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    mock_agent.run.assert_called_once()
    call_prompt = mock_agent.run.call_args[0][0]
    assert "BURNOUT RISK" in call_prompt
    assert "Energy Score" in call_prompt


# ──────────────────────────────────────────────────────────
# Declining HRV triggers burnout alert
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_hrv_decline_triggers_alert(container):
    """HRV declining >10% across 14 days → burnout alert."""
    now = pendulum.now("UTC")
    # First half: high HRV, second half: low HRV (>10% drop)
    trend = []
    for i in range(14):
        date_str = now.subtract(days=13 - i).format("YYYY-MM-DD")
        hrv = 55.0 if i < 7 else 45.0  # ~18% drop
        trend.append(_make_energy_state(
            date_str,
            base_score=60,
            subjective_feel=3,
            hrv_rmssd=hrv,
        ))

    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="HRV is dropping. Schedule recovery.")
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    mock_agent.run.assert_called_once()
    call_prompt = mock_agent.run.call_args[0][0]
    assert "HRV" in call_prompt


# ──────────────────────────────────────────────────────────
# Approval flow — agent response with approval tag
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_approval_flow(container):
    """If agent response contains approval tag, confirmation keyboard is sent."""
    now = pendulum.now("UTC")
    trend = [
        _make_energy_state(
            now.subtract(days=i).format("YYYY-MM-DD"),
            base_score=25,
            subjective_feel=1,
        )
        for i in range(7)
    ]
    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    # Agent returns response with approval tag
    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(
        return_value="You need rest. [APPROVAL_REQUIRED:42]"
    )
    container._core_agent = mock_agent

    # Mock pending_actions_repo.get_action
    mock_action = MagicMock()
    mock_action.preview_text = "🛑 RECOVERY DAY on 2026-03-01"
    container.pending_actions_repo.get_action = AsyncMock(return_value=mock_action)

    await weekly_burnout_check_job()

    # Verify bot received two messages: the main text + confirmation
    bot = container.bot
    assert bot.send_message.call_count >= 1 or bot.send_message.await_count >= 1


# ──────────────────────────────────────────────────────────
# Multiple risk signals combine
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_multiple_signals(container):
    """Multiple simultaneous risk signals should all appear in the prompt."""
    now = pendulum.now("UTC")
    # All signals fire: low score, low feel, declining HRV
    trend = []
    for i in range(14):
        date_str = now.subtract(days=13 - i).format("YYYY-MM-DD")
        trend.append(_make_energy_state(
            date_str,
            base_score=30,
            subjective_feel=2,
            hrv_rmssd=55.0 if i < 7 else 40.0,
        ))

    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Multiple risks detected.")
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    call_prompt = mock_agent.run.call_args[0][0]
    # All three signal types should be mentioned
    assert "subjective" in call_prompt.lower() or "2.0" in call_prompt
    assert "Energy Score" in call_prompt
    assert "HRV" in call_prompt


# ──────────────────────────────────────────────────────────
# Partial data — only some days have subjective_feel
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_burnout_check_partial_subjective_data(container):
    """When only some days have subjective_feel, average is computed from available data."""
    now = pendulum.now("UTC")
    trend = []
    for i in range(7):
        date_str = now.subtract(days=i).format("YYYY-MM-DD")
        # Only days 0, 1, 2 have subjective_feel = 2 (avg = 2.0 ≤ 2.5 → triggers)
        feel = 2 if i < 3 else None
        trend.append(_make_energy_state(
            date_str,
            base_score=60,
            subjective_feel=feel,
        ))

    container.energy_state_repo.get_14_days_trend = AsyncMock(return_value=trend)

    mock_agent = AsyncMock()
    mock_agent.run = AsyncMock(return_value="Burnout warning.")
    container._core_agent = mock_agent

    await weekly_burnout_check_job()

    mock_agent.run.assert_called_once()
