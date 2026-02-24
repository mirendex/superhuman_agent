import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message
from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, keep_typing
from src.utils.formatting import safe_reply
from src.services.message_service import process_user_text, resolve_text_response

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
        await progress.init_message("Processing request...", "🔄")
        result = await process_user_text(
            agent,
            system_state_repo,
            message.text,
            progress_callback=progress.send_status,
        )

        response_text, keyboard = await resolve_text_response(
            result,
            pending_actions_repo=container.pending_actions_repo,
            system_state_repo=system_state_repo,
        )

        edited = await progress.finish_with_response(response_text, reply_markup=keyboard)
        if not edited:
            await safe_reply(message, response_text, reply_markup=keyboard)

        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Text error: {e}")
        await progress.cleanup()
        await message.answer(f"⚠️ Error: {e}", parse_mode=None)
    finally:
        typing_task.cancel()