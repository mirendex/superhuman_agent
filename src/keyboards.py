from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from src.callback_data import ActionCallback, NutritionCallback, PlanningCallback

def get_planning_keyboard(show_approve=True):
    kb = []
    if show_approve:
        kb.append([
            InlineKeyboardButton(
                text="✅ Approve",
                callback_data=PlanningCallback(action="approve").pack()
            )
        ])
    kb.append([
        InlineKeyboardButton(
            text="❌ Cancel creation",
            callback_data=PlanningCallback(action="cancel").pack()
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_nutrition_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Log",
                callback_data=NutritionCallback(action="confirm").pack()
            ),
            InlineKeyboardButton(
                text="❌ Cancel",
                callback_data=NutritionCallback(action="cancel").pack()
            )
        ]
    ])

def get_confirmation_keyboard(action_id: int):
    """Keyboard to confirm a potentially destructive action."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Confirm",
                callback_data=ActionCallback(action="confirm", action_id=action_id).pack()
            ),
            InlineKeyboardButton(
                text="❌ Cancel",
                callback_data=ActionCallback(action="cancel", action_id=action_id).pack()
            )
        ]
    ])