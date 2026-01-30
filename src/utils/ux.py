import asyncio
import re
from loguru import logger
from aiogram import Bot
from aiogram.types import Message
from aiogram.exceptions import TelegramBadRequest

from src.infrastructure.container import get_container
from src.keyboards import get_confirmation_keyboard
from src.agents.core_agent import LifeOSAgent

async def keep_typing(chat_id: int, bot: Bot):
    """Показывает статус 'typing' пока агент думает."""
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4.0)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"Error in keep_typing: {e}")

class ProgressReporter:
    """
    Отправляет промежуточные сообщения о прогрессе для долгих операций.
    """
    def __init__(self, chat_id: int, bot_instance: Bot):
        self.chat_id = chat_id
        self.bot = bot_instance
        self.current_message = None
        self.last_status = ""
    
    async def init_message(self, initial_status: str = "Обрабатываю запрос...", emoji: str = "🔄"):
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
            except:
                pass
        self.current_message = None
        self.last_status = ""

async def continue_in_same_message(message: Message, base_text: str, system_prompt: str):
    """
    Запускает агента и дописывает его ответ в текущее сообщение.
    """
    container = get_container()
    agent = container.core_agent

    try:
        # 1. Показываем статус "Думаю..." прямо в сообщении
        await message.edit_text(
            f"{base_text}\n\n⏳ <i>Агент анализирует...</i>",
            parse_mode="HTML",
            reply_markup=None
        )
        
        # 2. Запускаем агента
        response = await agent.run(system_prompt)
        
        # Обработка тегов подтверждения в цепочке действий
        match = re.search(r'\[APPROVAL_REQUIRED:(\d+)\]', response)
        keyboard = None
        
        if match:
            action_id = int(match.group(1))
            keyboard = get_confirmation_keyboard(action_id)
            # Убираем тег из текста
            response = response.replace(match.group(0), "").strip()
            response += "\n\n❓ <b>Требуется подтверждение:</b>"

        # 3. Финальное обновление сообщения
        final_text = f"{base_text}\n\n{response}"
        
        # Используем parse_mode=None если есть ошибки форматирования
        try:
            await message.edit_text(final_text, parse_mode="HTML", reply_markup=keyboard)
        except TelegramBadRequest:
            # Fallback на plain text если HTML сломался
            clean_text = LifeOSAgent.strip_html(final_text)
            await message.edit_text(clean_text, parse_mode=None, reply_markup=keyboard)
        
        # Фоновое сжатие
        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Error continuing dialog: {e}")
        try:
            await message.edit_text(f"{base_text}\n\n⚠️ Ошибка агента: {e}", parse_mode="HTML")
        except:
            pass