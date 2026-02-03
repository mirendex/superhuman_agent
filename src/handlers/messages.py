import re
import asyncio
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message
from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, keep_typing
from src.utils.formatting import safe_reply
from src.keyboards import get_planning_keyboard, get_confirmation_keyboard

router = Router()

@router.message(F.text)
async def handle_text(message: Message):
    container = get_container()
    agent = container.core_agent
    memory = container.memory
    bot = container.bot
    
    typing_task = asyncio.create_task(keep_typing(message.chat.id, bot))
    progress = ProgressReporter(message.chat.id, bot)

    try:
        await progress.init_message("Обрабатываю запрос...", "🔄")
        response = await agent.run(message.text, progress_callback=progress.send_status)

        # --- HUMAN-IN-THE-LOOP CHECK ---
        # Ищем тег [APPROVAL_REQUIRED:123]
        match = re.search(r'\[APPROVAL_REQUIRED:(\d+)\]', response)

        keyboard = None
        if match:
            action_id = int(match.group(1))
            keyboard = get_confirmation_keyboard(action_id)
            # Убираем тег из текста
            response = response.replace(match.group(0), "").strip()
            response += "\n\n❓ <b>Требуется подтверждение:</b>"

        elif await memory.get_planning_phase() != "IDLE":
            current_phase = await memory.get_planning_phase()
            show_approve = (current_phase != "PHASE_0_INTERVIEW")
            keyboard = get_planning_keyboard(show_approve=show_approve)

        edited = await progress.finish_with_response(response, reply_markup=keyboard)
        if not edited:
            await safe_reply(message, response, reply_markup=keyboard)

        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Text error: {e}")
        await progress.cleanup()
        await message.answer(f"⚠️ Ошибка: {e}", parse_mode=None)
    finally:
        typing_task.cancel()