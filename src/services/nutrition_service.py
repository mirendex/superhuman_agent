from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional, Dict, Any, Callable, Awaitable

from src.keyboards import get_nutrition_keyboard
from src.tools.health_tools import log_nutrition_tool, GoogleFitManager
from src.tools.nutrition_tools import NutritionExpert


@dataclass
class NutritionPhotoResult:
    response_text: str
    reply_markup: Optional[object]
    nutrition_data: Dict[str, Any]
    dish_name: str
    calories: float
    portion_grams: float
    advice: str


async def process_nutrition_photo(
    *,
    agent,
    nutrition_repo,
    user_id: int,
    image_bytes: bytes,
    user_caption: str,
) -> NutritionPhotoResult:
    nutritionist = NutritionExpert(client=agent.client)
    fit_manager = GoogleFitManager()

    analysis_json = await nutritionist.analyze_food(image_bytes, user_caption)

    try:
        analysis = json.loads(analysis_json)
    except json.JSONDecodeError as exc:
        raise ValueError("Некорректный JSON от NutritionExpert") from exc

    dish_name = analysis.get("dish_name", "Неизвестное блюдо")
    calories = analysis.get("calories", 0)
    portion_grams = analysis.get("portion_grams", 0)

    nutrition_data = {
        "food_item_name": dish_name,
        "calories": calories,
        "protein": analysis.get("protein", 0),
        "fat": analysis.get("fat", 0),
        "carbs": analysis.get("carbs", 0),
        "meal_type": analysis.get("meal_type", "unknown"),
    }

    await nutrition_repo.save_pending_nutrition(user_id, nutrition_data)

    today_summary = await fit_manager.get_today_nutrition_summary()

    system_msg = {
        "role": "system",
        "content": (
            "Ты — опытный нутрициолог LifeOS. Твоя задача — дать краткий совет (1-2 предложения) перед приемом пищи."
            "Будь объективен. Если это вредно — скажи мягко, но честно."
        ),
    }
    user_msg = {
        "role": "user",
        "content": (
            f"Я хочу съесть: {dish_name} ({calories} ккал, Б{nutrition_data['protein']} Ж{nutrition_data['fat']} У{nutrition_data['carbs']}).\n"
            f"Сегодня уже съедено: {today_summary}.\n\n"
            "Дай совет: вписывается ли это в рацион? На что обратить внимание?"
        ),
    }

    llm_response = await agent.client.chat.completions.create(
        model=agent.model,
        messages=[system_msg, user_msg],
        max_tokens=200,
    )
    advice = llm_response.choices[0].message.content.strip()

    kbju_text = (
        f"⚖️ <b>{portion_grams}</b> г\n"
        f"🔥 <b>{calories}</b> ккал\n"
        f"🥩 Б: {nutrition_data['protein']}г | 🧈 Ж: {nutrition_data['fat']}г | 🍞 У: {nutrition_data['carbs']}г"
    )

    response_text = (
        f"🍽 <b>{dish_name}</b>\n"
        f"{kbju_text}\n\n"
        f"💡 <i>{advice}</i>\n\n"
        "📝 <b>Записать в журнал?</b>"
    )

    return NutritionPhotoResult(
        response_text=response_text,
        reply_markup=get_nutrition_keyboard(),
        nutrition_data=nutrition_data,
        dish_name=dish_name,
        calories=calories,
        portion_grams=portion_grams,
        advice=advice,
    )


async def confirm_pending_nutrition(
    nutrition_repo,
    user_id: int,
    log_func: Callable[[Dict[str, Any]], Awaitable[None]],
) -> Optional[Dict[str, Any]]:
    """Pop pending nutrition log and persist it via provided logger."""
    data = await nutrition_repo.pop_pending_nutrition(user_id)
    if not data:
        return None
    await log_func(data)
    return data


async def confirm_pending_nutrition_and_log(nutrition_repo, user_id: int) -> Optional[Dict[str, Any]]:
    """Pop pending nutrition log and persist it via Google Fit tool."""
    return await confirm_pending_nutrition(nutrition_repo, user_id, log_nutrition_tool)


async def cancel_pending_nutrition(nutrition_repo, user_id: int) -> bool:
    """Cancel pending nutrition entry for a user."""
    return await nutrition_repo.delete_pending_nutrition(user_id)
