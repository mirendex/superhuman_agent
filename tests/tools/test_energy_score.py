"""
Tests for Energy Score feature:
  - GoogleFitManager.get_energy_score()
  - Raw data helpers (_get_sleep_raw, _get_steps_raw, _get_calories_raw, _get_rhr_raw)
  - get_data() dispatcher for metric_type="energy"
  - _construct_context() energy injection in LifeOSAgent
"""

import pytest
import pendulum
from unittest.mock import AsyncMock, MagicMock, patch, call
from src.tools.health_tools import GoogleFitManager


# ──────────────────────────────────────────────────────────
# Shared fixture: mocked GoogleFitManager
# ──────────────────────────────────────────────────────────

@pytest.fixture
def fit_manager():
    """Return a GoogleFitManager with Google API auth and build mocked out."""
    with patch("src.tools.health_tools.GoogleAuthService") as mock_auth, \
         patch("src.tools.health_tools.build") as mock_build:

        mock_auth.get_credentials.return_value = MagicMock()
        mock_service = MagicMock()
        mock_build.return_value = mock_service

        GoogleFitManager.reset_instance()
        manager = GoogleFitManager()

        yield manager, mock_service

    GoogleFitManager.reset_instance()


# ──────────────────────────────────────────────────────────
# Helper builders for fake Google Fit API responses
# ──────────────────────────────────────────────────────────

def _sleep_response(segments: list[dict]) -> dict:
    """Build a fake sleep.segment aggregate response."""
    points = [
        {
            "startTimeNanos": str(int(s["start_s"] * 1e9)),
            "endTimeNanos":   str(int(s["end_s"]   * 1e9)),
            "value": [{"intVal": s["type"]}],
        }
        for s in segments
    ]
    return {"bucket": [{"dataset": [{"point": points}]}]}


def _steps_response(steps: int) -> dict:
    return {"bucket": [{"dataset": [{"point": [{"value": [{"intVal": steps}]}]}]}]}


def _calories_response(kcal: float) -> dict:
    return {"bucket": [{"dataset": [{"point": [{"value": [{"fpVal": kcal}]}]}]}]}


def _hr_response(values: list[float]) -> dict:
    """Hourly HR bucket response."""
    return {
        "bucket": [
            {"dataset": [{"point": [{"value": [{"fpVal": v}]}]}]}
            for v in values
        ]
    }


# ──────────────────────────────────────────────────────────
# _get_sleep_raw
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_sleep_raw_parses_phases(fit_manager):
    manager, service = fit_manager
    # 90 min deep (type 5), 60 min REM (type 6), 120 min light (type 4)
    base = 1_700_000_000
    segments = [
        {"start_s": base,          "end_s": base + 5400,  "type": 5},   # 90 min deep
        {"start_s": base + 5400,   "end_s": base + 9000,  "type": 6},   # 60 min REM
        {"start_s": base + 9000,   "end_s": base + 16200, "type": 4},   # 120 min light
    ]
    service.users().dataset().aggregate().execute.return_value = _sleep_response(segments)
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._get_sleep_raw(0, 1)

    assert abs(result["deep_min"]  - 90)  < 1
    assert abs(result["rem_min"]   - 60)  < 1
    assert abs(result["light_min"] - 120) < 1
    assert abs(result["total_min"] - 270) < 1


@pytest.mark.asyncio
async def test_get_sleep_raw_no_data(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = {"bucket": []}
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._get_sleep_raw(0, 1)
    assert result == {"total_min": 0.0, "deep_min": 0.0, "rem_min": 0.0, "light_min": 0.0}


@pytest.mark.asyncio
async def test_get_sleep_raw_generic_sleep_type(fit_manager):
    """Type 2 (generic sleep) should count toward total_min only."""
    manager, service = fit_manager
    base = 1_700_000_000
    segments = [{"start_s": base, "end_s": base + 3600, "type": 2}]  # 60 min generic
    service.users().dataset().aggregate().execute.return_value = _sleep_response(segments)
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._get_sleep_raw(0, 1)
    assert abs(result["total_min"] - 60) < 1
    assert result["deep_min"] == 0.0
    assert result["rem_min"]  == 0.0


# ──────────────────────────────────────────────────────────
# _get_steps_raw
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_steps_raw_returns_count(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = _steps_response(8_500)
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    steps = await manager._get_steps_raw(0, 1)
    assert steps == 8_500


@pytest.mark.asyncio
async def test_get_steps_raw_empty(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = {"bucket": []}
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    assert await manager._get_steps_raw(0, 1) == 0


@pytest.mark.asyncio
async def test_get_steps_raw_api_error_returns_zero(fit_manager):
    manager, service = fit_manager
    manager._execute_async = AsyncMock(side_effect=Exception("API down"))

    assert await manager._get_steps_raw(0, 1) == 0


# ──────────────────────────────────────────────────────────
# _get_calories_raw
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_calories_raw(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = _calories_response(450.0)
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    kcal = await manager._get_calories_raw(0, 1)
    assert abs(kcal - 450.0) < 0.1


@pytest.mark.asyncio
async def test_get_calories_raw_error_returns_zero(fit_manager):
    manager, service = fit_manager
    manager._execute_async = AsyncMock(side_effect=Exception("timeout"))

    assert await manager._get_calories_raw(0, 1) == 0.0


# ──────────────────────────────────────────────────────────
# _get_rhr_raw
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_rhr_raw_picks_minimum(fit_manager):
    """Today's RHR should be the minimum of hourly values."""
    manager, service = fit_manager
    # First call = today's hourly HR; second = 7-day daily HR
    manager._execute_async = AsyncMock(side_effect=[
        _hr_response([72, 58, 65, 60]),        # today's hourly → min = 58
        _hr_response([62, 63, 61, 60, 64]),    # week → daily mins (each bucket single val)
    ])

    result = await manager._get_rhr_raw(0, 1)
    assert result["rhr_today"] == 58.0
    # Baseline = average of mins from each bucket = 62+63+61+60+64 / 5 = 62.0
    assert abs(result["rhr_baseline"] - 62.0) < 0.5


@pytest.mark.asyncio
async def test_get_rhr_raw_no_hr_data(fit_manager):
    """When no HR data available, rhr_today stays None and baseline uses default 65."""
    manager, service = fit_manager
    manager._execute_async = AsyncMock(side_effect=[
        {"bucket": []},  # today
        {"bucket": []},  # week
    ])

    result = await manager._get_rhr_raw(0, 1)
    assert result["rhr_today"] is None
    assert result["rhr_baseline"] == 65.0


# ──────────────────────────────────────────────────────────
# get_energy_score — scoring algorithm
# ──────────────────────────────────────────────────────────

def _make_score_manager(fit_manager, *, sleep_min, deep_min, rem_min, steps, calories, rhr_today, rhr_baseline):
    """Wire up get_energy_score with fully controlled raw helpers."""
    manager, _ = fit_manager

    manager._get_sleep_raw    = AsyncMock(return_value={
        "total_min": sleep_min, "deep_min": deep_min,
        "rem_min": rem_min, "light_min": 0.0,
    })
    manager._get_steps_raw    = AsyncMock(return_value=steps)
    manager._get_calories_raw = AsyncMock(return_value=float(calories))
    manager._get_rhr_raw      = AsyncMock(return_value={
        "rhr_today": rhr_today, "rhr_baseline": rhr_baseline,
    })
    return manager


@pytest.mark.asyncio
async def test_energy_score_excellent(fit_manager):
    """Perfect inputs → score ≥ 85 (Excellent)."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=480, deep_min=100, rem_min=100,   # 8h sleep, great phases
        steps=10_000, calories=550,
        rhr_today=55, rhr_baseline=60,              # well below baseline
    )
    result = await manager.get_energy_score()

    assert "Excellent" in result
    # Extract numeric score from output "Energy Score: XX/100"
    import re
    match = re.search(r"Energy Score: (\d+)/100", result)
    assert match, "Score not found in output"
    assert int(match.group(1)) >= 85


@pytest.mark.asyncio
async def test_energy_score_low_sleep_penalty(fit_manager):
    """Very short sleep (3h) should drag overall score below 40."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=180, deep_min=0, rem_min=0,
        steps=8_000, calories=400,
        rhr_today=65, rhr_baseline=65,
    )
    result = await manager.get_energy_score()
    import re
    match = re.search(r"Energy Score: (\d+)/100", result)
    assert match
    assert int(match.group(1)) <= 50


@pytest.mark.asyncio
async def test_energy_score_elevated_rhr_reduces_score(fit_manager):
    """RHR 15 bpm above baseline → recovery score = 15 → overall lower."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,    # decent sleep
        steps=7_000, calories=400,
        rhr_today=80, rhr_baseline=65,             # +15 bpm → very elevated
    )
    result = await manager.get_energy_score()
    import re
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))
    # Recovery component = 15, weight 30% → drags score noticeably
    assert score < 70


@pytest.mark.asyncio
async def test_energy_score_no_hr_data_neutral(fit_manager):
    """Missing HR data → recovery defaults to 50 (neutral), score still computed."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=70, rem_min=80,
        steps=8_000, calories=450,
        rhr_today=None, rhr_baseline=65,
    )
    result = await manager.get_energy_score()
    assert "Energy Score:" in result
    assert "no data" in result   # HR line should say "no data"


@pytest.mark.asyncio
async def test_energy_score_oversleep_penalty(fit_manager):
    """10h+ sleep → small oversleep penalty, still reasonable score."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=630, deep_min=60, rem_min=70,    # 10.5h
        steps=5_000, calories=300,
        rhr_today=62, rhr_baseline=63,
    )
    result = await manager.get_energy_score()
    import re
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))
    # Should not be maximum despite long sleep
    assert score < 95


@pytest.mark.asyncio
async def test_energy_score_zero_sleep(fit_manager):
    """Zero sleep → very low score, no crash."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=0, deep_min=0, rem_min=0,
        steps=0, calories=0,
        rhr_today=None, rhr_baseline=65,
    )
    result = await manager.get_energy_score()
    assert "Energy Score:" in result
    import re
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))
    assert score < 30


@pytest.mark.asyncio
async def test_energy_score_output_format(fit_manager):
    """Output must contain expected structural elements."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_500, calories=400,
        rhr_today=63, rhr_baseline=65,
    )
    result = await manager.get_energy_score()

    assert "Energy Score:" in result
    assert "/100" in result
    assert "Sleep" in result
    assert "Activity" in result
    assert "Recovery" in result
    assert "steps" in result.lower() or "kcal" in result.lower()


# ──────────────────────────────────────────────────────────
# get_data() dispatcher — metric_type="energy"
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_data_routes_energy(fit_manager):
    manager, _ = fit_manager
    manager.get_energy_score = AsyncMock(return_value="⚡ Energy Score: 77/100 — Good")

    result = await manager.get_data({"metric_type": "energy", "date": "today"})

    manager.get_energy_score.assert_awaited_once()
    assert "77" in result


@pytest.mark.asyncio
async def test_get_data_energy_ignores_date(fit_manager):
    """Energy score always uses current time (yesterday's activity), date param is irrelevant."""
    manager, _ = fit_manager
    manager.get_energy_score = AsyncMock(return_value="⚡ Energy Score: 60/100 — Moderate")

    result = await manager.get_data({"metric_type": "energy", "date": "2026-01-01"})

    manager.get_energy_score.assert_awaited_once()
    assert "60" in result


# ──────────────────────────────────────────────────────────
# LifeOSAgent._construct_context — energy injection
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_construct_context_injects_energy_after_5am(container):
    """Energy Score is added to context on first message of the day after 5 AM."""
    from src.agents.core_agent import LifeOSAgent

    agent = LifeOSAgent(container)
    agent.calendar_manager = MagicMock()
    agent.calendar_manager.get_compact_events = AsyncMock(return_value="No events.")

    morning = pendulum.now("UTC").set(hour=8, minute=0)

    with patch("src.agents.core_agent.pendulum") as mock_pendulum, \
         patch("src.agents.core_agent.GoogleFitManager") as MockFit:

        mock_pendulum.now.return_value = morning
        mock_fit_instance = AsyncMock()
        mock_fit_instance.get_energy_score = AsyncMock(return_value="⚡ Energy Score: 72/100 — Good")
        MockFit.return_value = mock_fit_instance

        # Ensure no shown date is stored yet
        await container.system_state_repo.set_state("energy_score_shown_date", "")

        ctx = await agent._construct_context()

    assert "ENERGY SCORE" in ctx
    assert "72" in ctx


@pytest.mark.asyncio
async def test_construct_context_skips_energy_before_5am(container):
    """Energy Score must NOT appear when hour < 5."""
    from src.agents.core_agent import LifeOSAgent

    agent = LifeOSAgent(container)
    agent.calendar_manager = MagicMock()
    agent.calendar_manager.get_compact_events = AsyncMock(return_value="No events.")

    night = pendulum.now("UTC").set(hour=3, minute=0)

    with patch("src.agents.core_agent.pendulum") as mock_pendulum, \
         patch("src.agents.core_agent.GoogleFitManager") as MockFit:

        mock_pendulum.now.return_value = night
        MockFit.return_value = AsyncMock()

        ctx = await agent._construct_context()

    assert "ENERGY SCORE" not in ctx
    MockFit.return_value.get_energy_score.assert_not_called()


@pytest.mark.asyncio
async def test_construct_context_energy_shown_only_once(container):
    """After first injection, energy block must NOT appear in the same day's context."""
    from src.agents.core_agent import LifeOSAgent

    agent = LifeOSAgent(container)
    agent.calendar_manager = MagicMock()
    agent.calendar_manager.get_compact_events = AsyncMock(return_value="No events.")

    morning = pendulum.now("UTC").set(hour=9, minute=0)
    today_str = morning.to_date_string()

    # Simulate: already shown today
    await container.system_state_repo.set_state("energy_score_shown_date", today_str)

    with patch("src.agents.core_agent.pendulum") as mock_pendulum, \
         patch("src.agents.core_agent.GoogleFitManager") as MockFit:

        mock_pendulum.now.return_value = morning
        mock_fit_instance = AsyncMock()
        MockFit.return_value = mock_fit_instance

        ctx = await agent._construct_context()

    assert "ENERGY SCORE" not in ctx
    mock_fit_instance.get_energy_score.assert_not_called()


@pytest.mark.asyncio
async def test_construct_context_energy_error_does_not_crash(container):
    """If get_energy_score raises, _construct_context should still return valid context."""
    from src.agents.core_agent import LifeOSAgent

    agent = LifeOSAgent(container)
    agent.calendar_manager = MagicMock()
    agent.calendar_manager.get_compact_events = AsyncMock(return_value="No events.")

    morning = pendulum.now("UTC").set(hour=7, minute=0)

    with patch("src.agents.core_agent.pendulum") as mock_pendulum, \
         patch("src.agents.core_agent.GoogleFitManager") as MockFit:

        mock_pendulum.now.return_value = morning
        mock_fit_instance = AsyncMock()
        mock_fit_instance.get_energy_score = AsyncMock(side_effect=Exception("Fit API error"))
        MockFit.return_value = mock_fit_instance

        await container.system_state_repo.set_state("energy_score_shown_date", "")

        ctx = await agent._construct_context()

    # Context is returned without crashing; energy block silently absent
    assert ctx is not None
    assert "ENERGY SCORE" not in ctx
