"""
Tests for EnergyStateRepository:
  - save_metrics (insert & upsert)
  - get_by_date
  - get_14_days_trend
"""

import pytest
import pendulum


# ──────────────────────────────────────────────────────────
# save_metrics — insert
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_metrics_creates_new_record(memory):
    repo = memory.energy_state_repo

    entity = await repo.save_metrics(
        date="2026-02-20",
        base_score=72,
        hrv_rmssd=45.3,
        resting_hr=58.0,
    )

    assert entity.date == "2026-02-20"
    assert entity.base_score == 72
    assert entity.hrv_rmssd == pytest.approx(45.3)
    assert entity.resting_hr == pytest.approx(58.0)
    assert entity.subjective_feel is None
    assert entity.schedule_drain == 0


@pytest.mark.asyncio
async def test_save_metrics_upsert_updates_existing(memory):
    repo = memory.energy_state_repo

    # Insert
    await repo.save_metrics(date="2026-02-21", base_score=60)

    # Upsert — update base_score and add subjective_feel
    entity = await repo.save_metrics(
        date="2026-02-21",
        base_score=75,
        subjective_feel=4,
    )

    assert entity.base_score == 75
    assert entity.subjective_feel == 4

    # Verify only one record exists
    found = await repo.get_by_date("2026-02-21")
    assert found is not None
    assert found.base_score == 75


@pytest.mark.asyncio
async def test_save_metrics_partial_upsert_preserves_other_fields(memory):
    """Updating one field must not reset the others."""
    repo = memory.energy_state_repo

    await repo.save_metrics(
        date="2026-02-22",
        base_score=80,
        hrv_rmssd=50.0,
        resting_hr=55.0,
    )

    # Only update schedule_drain
    await repo.save_metrics(date="2026-02-22", schedule_drain=65)

    record = await repo.get_by_date("2026-02-22")
    assert record.base_score == 80          # unchanged
    assert record.hrv_rmssd == pytest.approx(50.0)  # unchanged
    assert record.schedule_drain == 65      # updated


# ──────────────────────────────────────────────────────────
# get_by_date
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_by_date_returns_none_for_missing(memory):
    repo = memory.energy_state_repo
    assert await repo.get_by_date("2099-01-01") is None


@pytest.mark.asyncio
async def test_get_by_date_returns_correct_record(memory):
    repo = memory.energy_state_repo
    await repo.save_metrics(date="2026-02-23", base_score=55)

    record = await repo.get_by_date("2026-02-23")
    assert record is not None
    assert record.base_score == 55


# ──────────────────────────────────────────────────────────
# get_14_days_trend
# ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_14_days_trend_returns_recent_records(memory):
    repo = memory.energy_state_repo

    now = pendulum.now("UTC")

    # Insert records for the last 7 days
    for i in range(7):
        date_str = now.subtract(days=i).format("YYYY-MM-DD")
        await repo.save_metrics(date=date_str, base_score=50 + i)

    trend = await repo.get_14_days_trend()

    assert len(trend) == 7
    # Should be sorted ASC by date
    dates = [r.date for r in trend]
    assert dates == sorted(dates)


@pytest.mark.asyncio
async def test_get_14_days_trend_excludes_old_records(memory):
    repo = memory.energy_state_repo

    now = pendulum.now("UTC")

    # Insert a record 20 days ago — should NOT appear
    await repo.save_metrics(
        date=now.subtract(days=20).format("YYYY-MM-DD"),
        base_score=30,
    )
    # Insert a record 5 days ago — SHOULD appear
    await repo.save_metrics(
        date=now.subtract(days=5).format("YYYY-MM-DD"),
        base_score=70,
    )

    trend = await repo.get_14_days_trend()

    assert len(trend) == 1
    assert trend[0].base_score == 70


@pytest.mark.asyncio
async def test_get_14_days_trend_empty_db(memory):
    repo = memory.energy_state_repo
    trend = await repo.get_14_days_trend()
    assert trend == []
