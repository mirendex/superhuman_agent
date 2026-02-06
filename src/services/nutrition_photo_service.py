from __future__ import annotations

from src.services.nutrition_service import process_nutrition_photo, NutritionPhotoResult


async def analyze_food_photo(
    *,
    agent,
    nutrition_repo,
    user_id: int,
    image_bytes: bytes,
    user_caption: str,
) -> NutritionPhotoResult:
    return await process_nutrition_photo(
        agent=agent,
        nutrition_repo=nutrition_repo,
        user_id=user_id,
        image_bytes=image_bytes,
        user_caption=user_caption,
    )
