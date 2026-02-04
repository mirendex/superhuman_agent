from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from src.callback_data import ActionCallback, NutritionCallback, PlanningCallback

def get_planning_keyboard(show_approve=True):
    kb = []
    if show_approve:
        kb.append([
            InlineKeyboardButton(
                text="✅ Утвердить",
                callback_data=PlanningCallback(action="approve").pack()
            )
        ])
    kb.append([
        InlineKeyboardButton(
            text="❌ Отменить создание",
            callback_data=PlanningCallback(action="cancel").pack()
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_nutrition_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Записать",
                callback_data=NutritionCallback(action="confirm").pack()
            ),
            InlineKeyboardButton(
                text="❌ Отмена",
                callback_data=NutritionCallback(action="cancel").pack()
            )
        ]
    ])

def get_confirmation_keyboard(action_id: int):
    """Клавиатура для подтверждения опасного действия."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Подтвердить",
                callback_data=ActionCallback(action="confirm", action_id=action_id).pack()
            ),
            InlineKeyboardButton(
                text="❌ Отмена",
                callback_data=ActionCallback(action="cancel", action_id=action_id).pack()
            )
        ]
    ])