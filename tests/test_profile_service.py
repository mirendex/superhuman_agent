import pytest

from src.services.profile_service import extract_profile_updates_from_text


def test_extract_profile_updates_from_text_height_weight_ru():
    updates = extract_profile_updates_from_text("Рост 183, вес 66.5")
    assert updates["height"] == 183
    assert updates["weight"] == 66.5


def test_extract_profile_updates_from_text_height_weight_en():
    updates = extract_profile_updates_from_text("height: 190cm, weight 72")
    assert updates["height"] == 190
    assert updates["weight"] == 72.0


def test_extract_profile_updates_from_text_no_match():
    assert extract_profile_updates_from_text("no bio data here") == {}
