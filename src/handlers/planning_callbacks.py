import asyncio
from loguru import logger
from aiogram import Router
from aiogram.types import CallbackQuery

from src.callback_data import PlanningCallback
from src.infrastructure.container import get_container
from src.keyboards import get_planning_keyboard
from src.services.planning_service import approve_current_stage, cancel_planning
from src.utils.ux import ProgressReporter

router = Router()


@router.callback_query(PlanningCallback.filter())
async def handle_planning_callbacks(
    callback: CallbackQuery,
    callback_data: PlanningCallback
):
    container = get_container()
    agent = container.core_agent
    system_state_repo = container.system_state_repo
    bot = container.bot

    action = callback_data.action  # approve | cancel

    # 1. Убираем клавиатуру у старого сообщения
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    if action == "cancel":
        await callback.answer("Отменяю...")
        response = await cancel_planning(agent)
        await callback.message.answer(response)

    elif action == "approve":
        await callback.answer("Принято! Генерирую следующий этап...", show_alert=False)

        # Используем ProgressReporter
        progress = ProgressReporter(callback.message.chat.id, bot)
        await progress.init_message("Анализирую утвержденный план...", "🤔")

        try:
            response, current_phase = await approve_current_stage(
                agent,
                system_state_repo,
                progress_callback=progress.send_status,
            )

            # Кнопки показываем, если планирование продолжается (не IDLE)
            keyboard = None
            if current_phase != "IDLE":
                keyboard = get_planning_keyboard(show_approve=True)

            # 4. Выводим ответ
            await progress.finish_with_response(response, reply_markup=keyboard)

            # Фоновое сжатие истории
            asyncio.create_task(agent.schedule_background_compression())

        except Exception as e:
            logger.error(f"Planning callback error: {e}")
            await progress.cleanup()
            await callback.message.answer(f"⚠️ Ошибка: {e}")
