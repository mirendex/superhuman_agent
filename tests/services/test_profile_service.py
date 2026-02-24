import pytest
from unittest.mock import AsyncMock

from src.services.profile_service import extract_profile_updates_from_text, UserProfileService


def test_extract_profile_updates_from_text_height_weight_en_sentence():
    updates = extract_profile_updates_from_text("height 183, weight 66.5")
    assert updates["height"] == 183
    assert updates["weight"] == 66.5


def test_extract_profile_updates_from_text_height_weight_en():
    updates = extract_profile_updates_from_text("height: 190cm, weight 72")
    assert updates["height"] == 190
    assert updates["weight"] == 72.0


def test_extract_profile_updates_from_text_no_match():
    assert extract_profile_updates_from_text("no bio data here") == {}


@pytest.mark.asyncio
async def test_sync_profile_from_text_updates():
    repo = AsyncMock()
    service = UserProfileService(repo)

    updates = await service.sync_profile_from_text("height 180, weight 70")

    assert updates == {"height": 180, "weight": 70.0}
    repo.update_profile_fields.assert_called_once_with({"height": 180, "weight": 70.0})


@pytest.mark.asyncio
async def test_sync_profile_from_text_no_updates():
    repo = AsyncMock()
    service = UserProfileService(repo)

    updates = await service.sync_profile_from_text("hello")

    assert updates is None
    repo.update_profile_fields.assert_not_called()


@pytest.mark.asyncio
async def test_sync_profile_from_text_handles_exception():
    repo = AsyncMock()
    repo.update_profile_fields.side_effect = RuntimeError("boom")
    service = UserProfileService(repo)

    updates = await service.sync_profile_from_text("height 180")

    assert updates is None
