import os
import sys
import asyncio
import logging
from io import BytesIO

# 1. Загрузка окружения ПЕРЕД всем остальным
from dotenv import load_dotenv
load_dotenv()

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart
# ВАЖНО: Новый импорт для настроек бота
from aiogram.client.default import DefaultBotProperties 

from src.agents.core_agent import LifeOSAgent
from src.tools.nutrition_tools import NutritionExpert

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = os.getenv("ALLOWED_USER_ID")

if not BOT_TOKEN:
    logger.error("Нет TELEGRAM_BOT_TOKEN")
    sys.exit(1)

# ВАЖНО: Исправленная инициализация бота для aiogram 3.7+
bot = Bot(
    token=BOT_TOKEN, 
    default=DefaultBotProperties(parse_mode="HTML")
)

dp = Dispatcher()

agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    await message.answer("🧠 <b>LifeOS активирован.</b>\nГотов к работе в <b>HTML</b> режиме.")

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    agent.memory.clear_history()
    await message.answer("🧹 Память очищена.")

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    
    msg = await message.answer("👀 Смотрю...")
    
    try:
        photo = message.photo[-1]
        file_io = BytesIO()
        await bot.download(photo, destination=file_io)
        
        analysis = await nutritionist.analyze_food(file_io.getvalue())
        
        # Сохраняем и редактируем
        agent.memory.add_message({"role": "user", "content": "[Фото еды]"})
        agent.memory.add_message({"role": "assistant", "content": analysis})
        
        try:
            await msg.edit_text(analysis)
        except Exception:
            # Если HTML сломался, отправляем без форматирования
            await msg.edit_text(analysis, parse_mode=None)
            
    except Exception as e:
        await msg.edit_text(f"Ошибка: {e}")

@dp.message(F.text)
async def handle_text(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return

    await bot.send_chat_action(chat_id=message.chat.id, action="typing")
    try:
        response = await agent.run(message.text)
        
        try:
            await message.answer(response)
        except Exception as e:
            logger.warning(f"HTML Error: {e}")
            # Если ошибка тегов, отправляем чистый текст
            await message.answer(response, parse_mode=None)
            
    except Exception as e:
        logger.error(f"Error: {e}")
        await message.answer(f"💥 {e}")

async def main():
    logger.info("Starting Bot...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        if sys.platform == 'win32':
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped")