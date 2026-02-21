from aiogram import Router
from aiogram.types import CallbackQuery

from src.callback_data import NutritionCallback
from src.infrastructure.container import get_container
from src.services.nutrition_service import confirm_pending_nutrition_and_log, cancel_pending_nutrition

router = Router()


@router.callback_query(NutritionCallback.filter())
async def handle_nutrition_callbacks(
    callback: CallbackQuery,
    callback_data: NutritionCallback
):
    container = get_container()
    nutrition_repo = container.nutrition_repo

    action = callback_data.action
    user_id = callback.from_user.id
    
    _SAVE_PROMPT = "\n\n📝 <b>Save to nutrition log?</b>"

    if action == "cancel":
        await cancel_pending_nutrition(nutrition_repo, user_id)
        original_text = callback.message.html_text or callback.message.text or ""
        clean_text = original_text.replace(_SAVE_PROMPT, "").rstrip()
        clean_text = f"{clean_text}\n\n❌ <b>Entry canceled</b>"
        try:
            await callback.message.edit_text(clean_text, parse_mode="HTML", reply_markup=None)
        except Exception:
            await callback.message.edit_reply_markup(reply_markup=None)
        await callback.answer("Canceled")

    elif action == "confirm":
        data = await confirm_pending_nutrition_and_log(nutrition_repo, user_id)
        if not data:
            await callback.answer("⚠️ Data is outdated", show_alert=True)
            await callback.message.edit_reply_markup(reply_markup=None)
            return

        await callback.answer("Saving...")

        original_text = callback.message.html_text or callback.message.text or ""
        clean_text = original_text.replace(_SAVE_PROMPT, "").rstrip()
        final_text = f"{clean_text}\n\n✅ <b>Saved to Google Fit</b>"

        try:
            await callback.message.edit_text(final_text, parse_mode="HTML", reply_markup=None)
        except Exception:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer(f"✅ Saved: {data['food_item_name']}")

