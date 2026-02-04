from aiogram.filters.callback_data import CallbackData


class PlanningCallback(CallbackData, prefix="plan"):
    action: str  # approve | cancel


class NutritionCallback(CallbackData, prefix="nutri"):
    action: str  # confirm | cancel


class ActionCallback(CallbackData, prefix="act"):
    action: str  # confirm | cancel
    action_id: int
