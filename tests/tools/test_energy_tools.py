"""
Tests for energy-related tools added in Part 1-2:
  - _fetch_hrv_rmssd (graceful degradation)
  - _get_hrv_raw (today + baseline)
  - HRV integration in get_energy_score (recovery_score adjustment)
  - log_subjective_energy_tool
  - evaluate_schedule_drain_tool
"""

import os
import re
import pytest
import pendulum
from unittest.mock import AsyncMock, MagicMock, patch

from src.tools.health_tools import GoogleFitManager, log_subjective_energy_tool


# ──────────────────────────────────────────────────────────
# Shared fixture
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


def _hrv_response(values: list[float]) -> dict:
    """Build a fake HRV RMSSD aggregate response."""
    points = [{"value": [{"fpVal": v}]} for v in values]
    return {"bucket": [{"dataset": [{"point": points}]}]}


def _hr_response(values: list[float]) -> dict:
    return {
        "bucket": [
            {"dataset": [{"point": [{"value": [{"fpVal": v}]}]}]}
            for v in values
        ]
    }


# ──────────────────────────────────────────────────────────
# _fetch_hrv_rmssd
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fetch_hrv_rmssd_returns_values(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = _hrv_response([42.5, 38.0])
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._fetch_hrv_rmssd(0, 1)

    assert len(result) == 2
    assert result[0] == pytest.approx(42.5)
    assert result[1] == pytest.approx(38.0)


@pytest.mark.asyncio
async def test_fetch_hrv_rmssd_empty_data(fit_manager):
    manager, service = fit_manager
    service.users().dataset().aggregate().execute.return_value = {"bucket": []}
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._fetch_hrv_rmssd(0, 1)
    assert result == []


@pytest.mark.asyncio
async def test_fetch_hrv_rmssd_api_error_graceful(fit_manager):
    """API error should return empty list, not raise."""
    manager, _ = fit_manager
    manager._execute_async = AsyncMock(side_effect=Exception("API unreachable"))

    result = await manager._fetch_hrv_rmssd(0, 1)
    assert result == []


@pytest.mark.asyncio
async def test_fetch_hrv_rmssd_filters_zero_values(fit_manager):
    """Zero / None fpVal entries should be excluded."""
    manager, service = fit_manager
    response = {
        "bucket": [{
            "dataset": [{
                "point": [
                    {"value": [{"fpVal": 45.0}]},
                    {"value": [{"fpVal": 0}]},     # should be excluded
                    {"value": [{"fpVal": 50.0}]},
                ]
            }]
        }]
    }
    service.users().dataset().aggregate().execute.return_value = response
    manager._execute_async = AsyncMock(side_effect=lambda r: r.execute())

    result = await manager._fetch_hrv_rmssd(0, 1)
    assert len(result) == 2
    assert 0 not in result


# ──────────────────────────────────────────────────────────
# _get_hrv_raw
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_hrv_raw_computes_today_and_baseline(fit_manager):
    manager, _ = fit_manager

    # First call = today (last 24h), second call = baseline (days -8…-1)
    manager._fetch_hrv_rmssd = AsyncMock(side_effect=[
        [40.0, 44.0],          # today → avg = 42
        [50.0, 48.0, 52.0],   # baseline → avg = 50
    ])

    result = await manager._get_hrv_raw()

    assert result["hrv_today"] == pytest.approx(42.0)
    assert result["hrv_baseline"] == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_get_hrv_raw_no_data(fit_manager):
    manager, _ = fit_manager
    manager._fetch_hrv_rmssd = AsyncMock(return_value=[])

    result = await manager._get_hrv_raw()

    assert result["hrv_today"] is None
    assert result["hrv_baseline"] is None


@pytest.mark.asyncio
async def test_get_hrv_raw_error_resilient(fit_manager):
    """Errors in fetch should not crash; fields stay None."""
    manager, _ = fit_manager
    manager._fetch_hrv_rmssd = AsyncMock(side_effect=Exception("timeout"))

    result = await manager._get_hrv_raw()
    assert result["hrv_today"] is None
    assert result["hrv_baseline"] is None


# ──────────────────────────────────────────────────────────
# HRV integration in get_energy_score
# ──────────────────────────────────────────────────────────

def _make_score_manager(fit_manager, *, sleep_min, deep_min, rem_min, steps,
                        calories, rhr_today, rhr_baseline,
                        hrv_today=None, hrv_baseline=None):
    """Wire up get_energy_score with fully controlled raw helpers."""
    manager, _ = fit_manager

    manager._get_sleep_raw = AsyncMock(return_value={
        "total_min": sleep_min, "deep_min": deep_min,
        "rem_min": rem_min, "light_min": 0.0,
    })
    manager._get_steps_raw = AsyncMock(return_value=steps)
    manager._get_calories_raw = AsyncMock(return_value=float(calories))
    manager._get_rhr_raw = AsyncMock(return_value={
        "rhr_today": rhr_today, "rhr_baseline": rhr_baseline,
    })
    manager._get_hrv_raw = AsyncMock(return_value={
        "hrv_today": hrv_today, "hrv_baseline": hrv_baseline,
    })
    return manager


@pytest.mark.asyncio
async def test_energy_score_hrv_severe_drop_penalty(fit_manager, container):
    """HRV drop >15% should reduce recovery score by 30."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63, rhr_baseline=65,
        hrv_today=40.0, hrv_baseline=50.0,  # 20% drop
    )

    result = await manager.get_energy_score()
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))

    # Without HRV penalty the score would be ~72; with -30 on recovery it drops
    assert score <= 65


@pytest.mark.asyncio
async def test_energy_score_hrv_moderate_drop_penalty(fit_manager, container):
    """HRV drop 10-15% should reduce recovery score by 15."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63, rhr_baseline=65,
        hrv_today=44.0, hrv_baseline=50.0,  # 12% drop
    )

    result = await manager.get_energy_score()
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))
    assert score < 70


@pytest.mark.asyncio
async def test_energy_score_hrv_no_drop_no_penalty(fit_manager, container):
    """HRV stable or improving → no penalty applied."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63, rhr_baseline=65,
        hrv_today=52.0, hrv_baseline=50.0,  # +4%, no drop
    )

    result = await manager.get_energy_score()
    score = int(re.search(r"Energy Score: (\d+)/100", result).group(1))
    # Should be the normal score without penalty (~72)
    assert score >= 68


@pytest.mark.asyncio
async def test_energy_score_hrv_none_no_penalty(fit_manager, container):
    """Missing HRV data → no penalty, no crash."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63, rhr_baseline=65,
        hrv_today=None, hrv_baseline=None,
    )

    result = await manager.get_energy_score()
    assert "Energy Score:" in result
    assert "HRV" in result


@pytest.mark.asyncio
async def test_energy_score_output_contains_hrv_line(fit_manager, container):
    """Output should contain HRV RMSSD info line."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63, rhr_baseline=65,
        hrv_today=45.0, hrv_baseline=50.0,
    )

    result = await manager.get_energy_score()
    assert "HRV RMSSD" in result
    assert "45.0" in result


@pytest.mark.asyncio
async def test_energy_score_persists_to_repository(fit_manager, container):
    """get_energy_score should save base_score, hrv_rmssd, resting_hr to DB."""
    manager = _make_score_manager(
        fit_manager,
        sleep_min=420, deep_min=60, rem_min=60,
        steps=7_000, calories=400,
        rhr_today=63.0, rhr_baseline=65.0,
        hrv_today=45.0, hrv_baseline=50.0,
    )

    await manager.get_energy_score()

    today_str = pendulum.now(tz=manager.user_tz).format("YYYY-MM-DD")
    repo = container.energy_state_repo
    record = await repo.get_by_date(today_str)

    assert record is not None
    assert record.base_score > 0
    assert record.resting_hr == pytest.approx(63.0)
    assert record.hrv_rmssd == pytest.approx(45.0)


# ──────────────────────────────────────────────────────────
# log_subjective_energy_tool
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_log_subjective_energy_valid_score(container):
    result = await log_subjective_energy_tool({"score": 4})

    assert "✅" in result
    assert "4/5" in result
    assert "Good" in result

    # Verify it was persisted
    today = pendulum.now(tz=os.getenv("USER_TIMEZONE", "Europe/Berlin")).format("YYYY-MM-DD")
    repo = container.energy_state_repo
    record = await repo.get_by_date(today)
    assert record is not None
    assert record.subjective_feel == 4


@pytest.mark.asyncio
async def test_log_subjective_energy_with_notes(container):
    result = await log_subjective_energy_tool({"score": 2, "notes": "Very tired after gym"})

    assert "✅" in result
    assert "2/5" in result
    assert "Very tired after gym" in result


@pytest.mark.asyncio
async def test_log_subjective_energy_invalid_score_too_high(container):
    result = await log_subjective_energy_tool({"score": 7})
    assert "⚠️" in result


@pytest.mark.asyncio
async def test_log_subjective_energy_invalid_score_too_low(container):
    result = await log_subjective_energy_tool({"score": 0})
    assert "⚠️" in result


@pytest.mark.asyncio
async def test_log_subjective_energy_missing_score(container):
    result = await log_subjective_energy_tool({})
    assert "⚠️" in result


@pytest.mark.asyncio
async def test_log_subjective_energy_boundary_1(container):
    result = await log_subjective_energy_tool({"score": 1})
    assert "✅" in result
    assert "Exhausted" in result


@pytest.mark.asyncio
async def test_log_subjective_energy_boundary_5(container):
    result = await log_subjective_energy_tool({"score": 5})
    assert "✅" in result
    assert "Full of energy" in result


# ──────────────────────────────────────────────────────────
# evaluate_schedule_drain_tool
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_evaluate_schedule_drain_tool_success(container):
    """With a mocked LLM response, should return drain score and persist it."""
    from src.tools.calendar_tools import evaluate_schedule_drain_tool, ScheduleDrain

    mock_drain = ScheduleDrain(drain_score=72, reasoning="Back-to-back meetings all day")

    with patch("src.tools.calendar_tools.list_calendar_events_tool", new_callable=AsyncMock) as mock_events, \
         patch("src.tools.calendar_tools.get_structured_client") as mock_llm_factory:

        mock_events.return_value = "09:00 Meeting\n10:00 Meeting\n11:00 Meeting"
        mock_llm = MagicMock()
        mock_llm.create = AsyncMock(return_value=mock_drain)
        mock_llm_factory.return_value = mock_llm

        result = await evaluate_schedule_drain_tool({"date": "2026-02-25"})

    assert "72/100" in result
    assert "Back-to-back" in result

    # Verify persistence
    record = await container.energy_state_repo.get_by_date("2026-02-25")
    assert record is not None
    assert record.schedule_drain == 72


@pytest.mark.asyncio
async def test_evaluate_schedule_drain_tool_llm_error(container):
    """If LLM returns None, tool should return graceful error."""
    from src.tools.calendar_tools import evaluate_schedule_drain_tool

    with patch("src.tools.calendar_tools.list_calendar_events_tool", new_callable=AsyncMock) as mock_events, \
         patch("src.tools.calendar_tools.get_structured_client") as mock_llm_factory:

        mock_events.return_value = "09:00 Meeting"
        mock_llm = MagicMock()
        mock_llm.create = AsyncMock(return_value=None)
        mock_llm_factory.return_value = mock_llm

        result = await evaluate_schedule_drain_tool({"date": "2026-02-25"})

    assert "⚠️" in result


@pytest.mark.asyncio
async def test_evaluate_schedule_drain_tool_today_resolves(container):
    """Passing 'today' should resolve to current date string."""
    from src.tools.calendar_tools import evaluate_schedule_drain_tool, ScheduleDrain

    mock_drain = ScheduleDrain(drain_score=30, reasoning="Light day")

    with patch("src.tools.calendar_tools.list_calendar_events_tool", new_callable=AsyncMock) as mock_events, \
         patch("src.tools.calendar_tools.get_structured_client") as mock_llm_factory:

        mock_events.return_value = "Nothing scheduled"
        mock_llm = MagicMock()
        mock_llm.create = AsyncMock(return_value=mock_drain)
        mock_llm_factory.return_value = mock_llm

        result = await evaluate_schedule_drain_tool({"date": "today"})

    assert "30/100" in result
    # Should have called list_calendar_events_tool with resolved date, not "today"
    call_args = mock_events.call_args[0][0]
    assert call_args["date"] != "today"
