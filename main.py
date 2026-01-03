import os
import sys
import asyncio
import logging
import json
from io import BytesIO

# 1. Загрузка переменных окружения
from dotenv import load_dotenv
load_dotenv()

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart
from aiogram.client.default import DefaultBotProperties 

from src.agents.core_agent import LifeOSAgent
from src.tools.nutrition_tools import NutritionExpert

# Логирование
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Токены
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = os.getenv("ALLOWED_USER_ID")

if not BOT_TOKEN:
    logger.error("CRITICAL: Нет TELEGRAM_BOT_TOKEN")
    sys.exit(1)

# Инициализация с HTML
bot = Bot(
    token=BOT_TOKEN, 
    default=DefaultBotProperties(parse_mode="HTML")
)

dp = Dispatcher()
agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)

# --- ХЭНДЛЕРЫ ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    await message.answer(
        "🧠 <b>LifeOS v3.1 (Stable)</b>\n\n"
        "Система работает штатно. Двойные сообщения устранены.\n"
        "Отправь фото еды или напиши задачу."
    )

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    agent.memory.clear_history()
    await message.answer("🧹 Память очищена.")

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    """
    Обработка фото:
    Теперь все происходит в ОДНОМ сообщении, которое обновляется.
    """
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    
    # 1. Отправляем "думаю..."
    msg = await message.answer("👀 <i>Анализирую фото...</i>")
    
    try:
        # 2. Скачиваем
        photo = message.photo[-1]
        file_io = BytesIO()
        await bot.download(photo, destination=file_io)
        
        # 3. Анализ Vision
        analysis_json_str = await nutritionist.analyze_food(file_io.getvalue())
        
        try:
            data = json.loads(analysis_json_str)
            # Формируем текст анализа
            base_report = (
                f"🥗 <b>{data.get('dish_name', 'Блюдо')}</b>\n"
                f"🔥 {data.get('calories')} ккал | 🥩 Б: {data.get('protein')} | 🥑 Ж: {data.get('fat')} | 🥖 У: {data.get('carbs')}\n"
                f"<i>{data.get('summary', '')}</i>"
            )
        except:
            base_report = f"🥗 <b>Анализ:</b>\n{analysis_json_str}"
            data = None

        # 4. Показываем результат анализа (обновляем сообщение)
        await msg.edit_text(base_report + "\n\n⏳ <i>Записываю в Google Fit...</i>")

        # 5. Запись в Fit (скрыто через агента)
        if data:
            hidden_prompt = (
                f"SYSTEM_EVENT: Пользователь съел это. JSON: {analysis_json_str}. "
                f"Вызови log_nutrition. Верни только краткий статус (например '✅ Записано')."
            )
            fit_response = await agent.run(hidden_prompt)
            
            # 6. Финальное обновление того же сообщения
            final_text = f"{base_report}\n\n{fit_response}"
            try:
                await msg.edit_text(final_text)
            except:
                # Если вдруг ошибка форматирования в ответе агента
                await msg.edit_text(final_text, parse_mode=None)

    except Exception as e:
        logger.error(f"Photo Error: {e}")
        await msg.edit_text(f"⚠️ Ошибка: {e}")

@dp.message(F.text)
async def handle_text(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return

    await bot.send_chat_action(chat_id=message.chat.id, action="typing")
    try:
        response = await agent.run(message.text)
        try:
            await message.answer(response)
        except Exception as e:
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