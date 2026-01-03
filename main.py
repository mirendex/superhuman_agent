import os
import sys
import asyncio
import logging
from dotenv import load_dotenv
load_dotenv()

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart
from aiogram.client.default import DefaultBotProperties 
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from src.agents.core_agent import LifeOSAgent
from src.tools.nutrition_tools import NutritionExpert
from src.tools.calendar_tools import GoogleCalendarManager
from src.database.memory import AgentMemory
from src.tools.health_tools import get_health_data_tool # Импортируем инструмент

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = str(os.getenv("ALLOWED_USER_ID"))

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()

# Инициализация
agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)
scheduler = AsyncIOScheduler()
memory = AgentMemory()
calendar = GoogleCalendarManager()

# --- ПРОАКТИВНЫЕ ЗАДАЧИ ---

async def daily_health_check():
    """
    [NEW] Проактивная проверка каждое утро.
    Если сон плохой — агент предупредит и предложит изменить планы.
    """
    try:
        # 1. Получаем сон за сегодня (ночь)
        sleep_report = get_health_data_tool({"metric_type": "sleep", "date": "today"})
        
        # 2. Быстрый анализ (можно через LLM, можно правилами)
        # Если в ответе есть слова про мало сна или ошибку
        if "Сон" in sleep_report: 
            # Вызываем агента для оценки
            prompt = (
                f"SYSTEM_EVENT: Утренняя проверка биометрии. Данные: {sleep_report}. "
                "Если сон был короче 6 часов, напиши пользователю ПРЕДУПРЕЖДЕНИЕ и предложи облегчить расписание на сегодня. "
                "Если сон норм — просто пожелай хорошего дня."
            )
            response = await agent.run(prompt)
            await bot.send_message(ALLOWED_USER_ID, f"🩺 <b>Health Check</b>\n\n{response}")
            
    except Exception as e:
        logger.error(f"Health check error: {e}")

async def morning_briefing():
    try:
        prompt = "SYSTEM_EVENT: Morning Briefing. Чекни календарь и цели. Дай саммари."
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌅 <b>Доброе утро!</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Briefing error: {e}")

async def weekly_review_job():
    try:
        prompt = "SYSTEM_EVENT: Weekly Review. Вызови perform_weekly_review_tool."
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"📊 <b>Итоги недели</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Review error: {e}")

# --- ХЭНДЛЕРЫ ---
# (Оставляем как есть, только добавляем проверку доступа)

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    await message.answer("🚀 <b>LifeOS v2.0 (Vector Memory + Critic)</b>")

@dp.message(F.text)
async def handle_text(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    await bot.send_chat_action(chat_id=message.chat.id, action="typing")
    try:
        response = await agent.run(message.text)
        await message.answer(response)
    except Exception as e:
        await message.answer(f"⚠️ Error: {e}")

async def main():
    # 1. Health Check (08:00) - Раньше брифинга, чтобы успеть поменять планы
    scheduler.add_job(daily_health_check, CronTrigger(hour=8, minute=0))
    # 2. Briefing (09:00)
    scheduler.add_job(morning_briefing, CronTrigger(hour=9, minute=0))
    # 3. Weekly Review (Вс 21:00)
    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=21, minute=0))
    
    scheduler.start()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())