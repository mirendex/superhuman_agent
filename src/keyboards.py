from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

def get_planning_keyboard(show_approve=True):
    kb = []
    if show_approve:
        kb.append([InlineKeyboardButton(text="✅ Утвердить", callback_data="plan_approve")])
    kb.append([InlineKeyboardButton(text="❌ Отменить создание", callback_data="plan_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_nutrition_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Записать", callback_data="nutri_confirm"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="nutri_cancel")
        ]
    ])

def get_confirmation_keyboard(action_id: int):
    """Клавиатура для подтверждения опасного действия."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"confirm_act_{action_id}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancel_act_{action_id}")
        ]
    ])