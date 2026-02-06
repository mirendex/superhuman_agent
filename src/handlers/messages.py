import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message
from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, keep_typing
from src.utils.formatting import safe_reply
from src.keyboards import get_planning_keyboard, get_confirmation_keyboard
from src.services.message_service import process_user_text

router = Router()

@router.message(F.text)
async def handle_text(message: Message):
    container = get_container()
    agent = container.core_agent
    system_state_repo = container.system_state_repo
    bot = container.bot
    
    typing_task = asyncio.create_task(keep_typing(message.chat.id, bot))
    progress = ProgressReporter(message.chat.id, bot)

    try:
        await progress.init_message("Обрабатываю запрос...", "🔄")
        result = await process_user_text(
            agent,
            system_state_repo,
            message.text,
            progress_callback=progress.send_status,
        )

        keyboard = None
        if result.approval_action_id is not None:
            keyboard = get_confirmation_keyboard(result.approval_action_id)
        elif result.planning_phase:
            show_approve = result.planning_phase != "PHASE_0_INTERVIEW"
            keyboard = get_planning_keyboard(show_approve=show_approve)

        edited = await progress.finish_with_response(result.response, reply_markup=keyboard)
        if not edited:
            await safe_reply(message, result.response, reply_markup=keyboard)

        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Text error: {e}")
        await progress.cleanup()
        await message.answer(f"⚠️ Ошибка: {e}", parse_mode=None)
    finally:
        typing_task.cancel()