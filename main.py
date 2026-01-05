import os
import sys
import asyncio
import logging
import pendulum
from dotenv import load_dotenv

# Загрузка переменных окружения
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
from src.tools.health_tools import get_health_data_tool

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Конфигурация из .env
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = str(os.getenv("ALLOWED_USER_ID"))
USER_TZ = os.getenv("USER_TIMEZONE", "Europe/Berlin")

# Инициализация бота и диспетчера
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()

# Инициализация компонентов системы
agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)
scheduler = AsyncIOScheduler(timezone=USER_TZ)
memory = AgentMemory()
calendar = GoogleCalendarManager()

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---

async def _keep_typing(chat_id: int):
    """
    Фоновая задача, которая поддерживает статус 'печатает',
    пока агент думает. Telegram сбрасывает статус каждые ~5 сек,
    поэтому мы обновляем его каждые 4 сек.
    """
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4.0)
    except asyncio.CancelledError:
        pass # Задача отменена, это нормально
    except Exception as e:
        logger.error(f"Error in keep_typing: {e}")

# --- ПРОАКТИВНЫЕ ЗАДАЧИ (SCHEDULER) ---

async def daily_health_check():
    """
    Проверка биометрии ранним утром (08:00).
    Если сон был критически плохим, агент отправит предупреждение.
    """
    try:
        logger.info("Запуск daily_health_check...")
        # Получаем данные о сне за текущую ночь
        sleep_report = get_health_data_tool({"metric_type": "sleep", "date": "today"})
        
        if "Сон" in sleep_report: 
            prompt = (
                f"SYSTEM_EVENT: Утренняя проверка биометрии. Данные: {sleep_report}. "
                "Если сон был короче 6 часов, напиши пользователю короткое предупреждение "
                "о рисках высокой нагрузки сегодня. Если сон в норме — проигнорируй этот ивент."
            )
            response = await agent.run(prompt)
            if response and "ПРЕДУПРЕЖДЕНИЕ" in response.upper():
                await bot.send_message(ALLOWED_USER_ID, f"🩺 <b>Health Alert</b>\n\n{response}")
            
    except Exception as e:
        logger.error(f"Ошибка в daily_health_check: {e}")

async def morning_briefing():
    """
    Умный синтез дня (09:00).
    Объединяет сон, календарь и долгосрочные цели.
    """
    try:
        logger.info("Запуск morning_briefing...")
        today_str = pendulum.now(USER_TZ).to_date_string()
        
        # 1. Собираем контекст из разных модулей
        sleep_data = get_health_data_tool({"metric_type": "sleep", "date": "today"})
        calendar_data = calendar.list_events(today_str, days=1)
        active_goal = memory.get_active_goals_context()
        
        # 2. Формируем комплексный запрос агенту
        prompt = (
            f"SYSTEM_EVENT: Morning Briefing.\n\n"
            f"КОНТЕКСТ:\n"
            f"- 🛌 СОН: {sleep_data}\n"
            f"- 📅 КАЛЕНДАРЬ: {calendar_data}\n"
            f"- 🎯 ТЕКУЩАЯ ЦЕЛЬ: {active_goal}\n\n"
            f"ЗАДАЧА: Проанализируй данные. Если сон плохой, предложи облегчить график. "
            f"Если есть свободные окна, предложи сделать шаг к цели. "
            f"Напиши вдохновляющий, но реалистичный план на день."
        )
        
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌅 <b>Доброе утро!</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка в morning_briefing: {e}")

async def weekly_review_job():
    """
    Автоматическое ревью недели (Воскресенье, 21:00).
    """
    try:
        logger.info("Запуск weekly_review_job...")
        prompt = "SYSTEM_EVENT: Weekly Review. Вызови инструмент perform_weekly_review_tool и подведи итоги."
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"📊 <b>Итоги недели</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка в weekly_review_job: {e}")

# --- ОБРАБОТЧИКИ СООБЩЕНИЙ (HANDLERS) ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    """Команда /start"""
    if str(message.from_user.id) != ALLOWED_USER_ID:
        return
    await message.answer(
        "🚀 <b>LifeOS v2.5 Online</b>\n\n"
        "Я готов управлять твоим календарем, следить за здоровьем и двигать тебя к целям.\n"
        "Используй обычный язык для команд или /reset для сброса контекста."
    )

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    """Сброс памяти текущей сессии"""
    if str(message.from_user.id) != ALLOWED_USER_ID:
        return
    response = await agent.run("/reset")
    await message.answer(response)

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    """Анализ еды по фотографии"""
    if str(message.from_user.id) != ALLOWED_USER_ID:
        return
    
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    
    # Запускаем "вечный" статус печатает, пока идет анализ
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        # Вызов эксперта по питанию
        analysis_json = await nutritionist.analyze_food(file_content.read())
        
        # Передаем результат основному агенту для логирования в Google Fit и ответа
        prompt = f"SYSTEM_EVENT: Пользователь прислал фото еды. Результат анализа: {analysis_json}. Запиши это в лог питания и дай совет."
        response = await agent.run(prompt)
        
        await msg.edit_text(response)
    except Exception as e:
        logger.error(f"Photo analysis error: {e}")
        await msg.edit_text(f"⚠️ Не удалось распознать еду: {e}")
    finally:
        typing_task.cancel() # Останавливаем статус

@dp.message(F.text)
async def handle_text(message: types.Message):
    """Основной обработчик текстовых запросов"""
    if str(message.from_user.id) != ALLOWED_USER_ID:
        return
    
    # Запускаем фоновую задачу, которая будет слать "typing" каждые 4 сек
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        response = await agent.run(message.text)
        await message.answer(response)
    except Exception as e:
        logger.error(f"Text handler error: {e}")
        await message.answer(f"⚠️ <b>Ошибка:</b> {e}")
    finally:
        # Гарантированно убиваем задачу тайпинга, даже если была ошибка
        typing_task.cancel()

# --- ЗАПУСК СИСТЕМЫ ---

async def main():
    # Настройка расписания
    # 1. Проверка здоровья (08:00)
    scheduler.add_job(daily_health_check, CronTrigger(hour=8, minute=0))
    # 2. Утренний брифинг (09:00)
    scheduler.add_job(morning_briefing, CronTrigger(hour=9, minute=0))
    # 3. Еженедельный отчет (Вс, 21:00)
    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=21, minute=0))
    
    scheduler.start()
    
    # Запуск бота
    logger.info("LifeOS Bot запущен...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")