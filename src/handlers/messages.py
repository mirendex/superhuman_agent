import asyncio
import json
from loguru import logger
from aiogram import Router, F
from aiogram.types import Message
from src.infrastructure.container import get_container
from src.utils.ux import ProgressReporter, keep_typing
from src.utils.formatting import safe_reply
from src.utils.html_cleaner import sanitize_html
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
        await progress.init_message("Processing request...", "🔄")
        result = await process_user_text(
            agent,
            system_state_repo,
            message.text,
            progress_callback=progress.send_status,
        )

        keyboard = None
        response_text = result.response

        if result.approval_action_ids:
            first_id = result.approval_action_ids[0]
            remaining_ids = result.approval_action_ids[1:]
            action = await container.pending_actions_repo.get_action(first_id)
            preview = sanitize_html(action.preview_text) if action else "Draft created."
            
            if result.response.strip():
                response_text = f"{result.response}\n\n{preview}\n\n❓ <b>Confirmation required:</b>"
            else:
                response_text = f"{preview}\n\n❓ <b>Confirmation required:</b>"
                
            keyboard = get_confirmation_keyboard(first_id)

            if result.approval_batch_id and remaining_ids:
                await system_state_repo.set_state(
                    f"approval_queue:{result.approval_batch_id}",
                    json.dumps(remaining_ids, ensure_ascii=False),
                )
        elif result.planning_phase:
            show_approve = result.planning_phase != "PHASE_0_INTERVIEW"
            keyboard = get_planning_keyboard(show_approve=show_approve)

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