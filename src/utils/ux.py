import asyncio
import json
from loguru import logger
from aiogram import Bot
from aiogram.types import Message
from aiogram.exceptions import TelegramBadRequest

from src.infrastructure.container import get_container
from src.keyboards import get_confirmation_keyboard
from src.utils.formatting import TelegramFormatter
from src.utils.html_cleaner import sanitize_html
from src.services.agent_response_processor import AgentResponseProcessor

async def keep_typing(chat_id: int, bot: Bot):
    """Show 'typing' status while the agent is processing."""
    while True:
        try:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4.0)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"keep_typing network hiccup, retrying in 5s: {e}")
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                break

class ProgressReporter:
    """
    Sends intermediate progress messages for long operations.
    """
    def __init__(self, chat_id: int, bot_instance: Bot):
        self.chat_id = chat_id
        self.bot = bot_instance
        self.current_message = None
        self.last_status = ""
    
    async def init_message(self, initial_status: str = "Processing request...", emoji: str = "🔄"):
        text = f"{emoji} <i>{initial_status}</i>"
        self.last_status = initial_status
        try:
            self.current_message = await self.bot.send_message(self.chat_id, text)
        except Exception as e:
            logger.warning(f"Progress init error: {e}")
    
    async def send_status(self, status: str, emoji: str = "⏳"):
        if status == self.last_status:
            return
        self.last_status = status
        text = f"{emoji} <i>{status}</i>"
        try:
            if self.current_message:
                await self.current_message.edit_text(text)
            else:
                self.current_message = await self.bot.send_message(self.chat_id, text)
        except TelegramBadRequest:
            pass
        except Exception as e:
            logger.warning(f"Progress reporter error: {e}")
    
    async def finish_with_response(self, response: str, reply_markup=None) -> bool:
        if not self.current_message:
            return False
        try:
            await self.current_message.edit_text(response, reply_markup=reply_markup)
            return True
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                return True
            return False
        except Exception as e:
            logger.warning(f"Progress finish error: {e}")
            return False
    
    async def cleanup(self):
        if self.current_message:
            try:
                await self.current_message.delete()
            except Exception:
                pass
        self.current_message = None
        self.last_status = ""

async def continue_in_same_message(message: Message, base_text: str, system_prompt: str):
    """
    Runs agent and appends its response into current message.
    """
    container = get_container()
    agent = container.core_agent

    try:
        # 1. Show "Thinking..." status directly in message
        await message.edit_text(
            f"{base_text}\n\n⏳ <i>Agent is analyzing...</i>",
            parse_mode="HTML",
            reply_markup=None
        )
        
        # 2. Run the agent
        response = await agent.run(system_prompt)
        
        # Handle approval tags in action chain
        parsed = AgentResponseProcessor.parse_approval_tag(response)
        keyboard = None
        final_text = f"{base_text}\n\n{parsed.response}"

        if parsed.approval_action_ids:
            pending_actions_repo = container.pending_actions_repo
            system_state_repo = container.system_state_repo
            first_id = parsed.approval_action_ids[0]
            remaining_ids = parsed.approval_action_ids[1:]
            action = await pending_actions_repo.get_action(first_id)
            preview = sanitize_html(action.preview_text) if action else "Draft created."
            
            if parsed.response.strip():
                final_text = f"{base_text}\n\n{parsed.response}\n\n{preview}\n\n❓ <b>Confirmation required:</b>"
            else:
                final_text = f"{base_text}\n\n{preview}\n\n❓ <b>Confirmation required:</b>"
                
            keyboard = get_confirmation_keyboard(first_id)

            if parsed.approval_batch_id and remaining_ids:
                await system_state_repo.set_state(
                    f"approval_queue:{parsed.approval_batch_id}",
                    json.dumps(remaining_ids, ensure_ascii=False),
                )

        # 3. Final message update
        # Use parse_mode=None if formatting errors occur
        try:
            await message.edit_text(final_text, parse_mode="HTML", reply_markup=keyboard)
        except TelegramBadRequest:
            # Fallback to plain text if HTML is broken
            clean_text = TelegramFormatter.strip_html(final_text)
            await message.edit_text(clean_text, parse_mode=None, reply_markup=keyboard)
        
        # Background compression
        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Error continuing dialog: {e}")
        try:
            await message.edit_text(f"{base_text}\n\n⚠️ Agent error: {e}", parse_mode="HTML")
        except Exception:
            pass