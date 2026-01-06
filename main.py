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
    Фоновая задача, которая поддерживает статус 'печатает'
    """
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4.0)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"Error in keep_typing: {e}")

# --- НОВАЯ ПРОАКТИВНАЯ ЗАДАЧА (ВЕЧЕРНИЙ ЦИКЛ) ---

async def evening_daily_review():
    """
    Единый вечерний запуск (21:30).
    1. Анализ прошедшего дня (выполненные задачи + шаги).
    2. Планирование следующего дня (проверка расписания).
    """
    try:
        logger.info("Запуск evening_daily_review...")
        
        now = pendulum.now(USER_TZ)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        # 1. Сбор данных
        # Шаги за сегодня (к вечеру данные уже должны быть точными)
        steps_data = get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        # Календарь: что было сегодня и что будет завтра
        # today_events покажет, что планировалось. Агент сравнит это с фактом (можно добавить промпт "что ты сделал?")
        today_calendar = calendar.list_events(today_str, days=1) 
        tomorrow_calendar = calendar.list_events(tomorrow_str, days=1)
        
        active_goal = memory.get_active_goals_context()
        
        # 2. Формируем промпт для Agents
        prompt = (
            f"SYSTEM_EVENT: Evening Review & Planning.\n\n"
            f"📅 ДАННЫЕ ЗА СЕГОДНЯ ({today_str}):\n"
            f"- Активность: {steps_data}\n"
            f"- Расписание (было): {today_calendar}\n\n"
            f"🔮 ДАННЫЕ НА ЗАВТРА ({tomorrow_str}):\n"
            f"- План: {tomorrow_calendar}\n\n"
            f"🎯 ЦЕЛЬ: {active_goal}\n\n"
            f"ЗАДАЧА:\n"
            f"1. Подведи короткий итог дня. Если шагов мало — пожури. Если много задач — похвали.\n"
            f"2. Посмотри на ЗАВТРА. Есть ли там 'дыры' в расписании? Если да — предложи заполнить их шагами к Цели.\n"
            f"3. Если завтра перегруз — предложи оптимизацию.\n"
            f"4. Спроси пользователя: 'Какие планы утвердить на завтра? Может добавить спорт или Deep Work?'"
        )
        
        # Отправляем сообщение
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌙 <b>Вечерний брифинг</b>\n\n{response}")
        
    except Exception as e:
        logger.error(f"Ошибка в evening_daily_review: {e}")

async def weekly_review_job():
    """
    Автоматическое ревью недели (Воскресенье, 22:00, после дневного отчета).
    """
    try:
        logger.info("Запуск weekly_review_job...")
        prompt = "SYSTEM_EVENT: Weekly Review. Вызови инструмент perform_weekly_review_tool и подведи большие итоги недели."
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
        "🚀 <b>LifeOS v2.6 (Evening Mode)</b>\n\n"
        "Я перешел в режим 'Вечерний СЕО'.\n"
        "Я не буду будить тебя утром. Мы будем подводить итоги и планировать день в 21:30."
    )

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    response = await agent.run("/reset")
    await message.answer(response)

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        analysis_json = await nutritionist.analyze_food(file_content.read())
        
        prompt = f"SYSTEM_EVENT: Фото еды. Анализ: {analysis_json}. Запиши в лог и дай совет."
        response = await agent.run(prompt)
        await msg.edit_text(response)
    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text(f"⚠️ Ошибка: {e}")
    finally:
        typing_task.cancel()

@dp.message(F.text)
async def handle_text(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    try:
        # Небольшой хак: если пользователь пишет "Доброе утро" первым, можно ответить краткой сводкой
        # Но пока оставим стандартный run
        response = await agent.run(message.text)
        await message.answer(response)
    except Exception as e:
        logger.error(f"Text error: {e}")
        await message.answer(f"⚠️ <b>Ошибка:</b> {e}")
    finally:
        typing_task.cancel()

# --- ЗАПУСК СИСТЕМЫ ---

async def main():
    # Настройка расписания
    
    # 1. Единый вечерний брифинг (22:30)
    # Это лучшее время: ужин прошел, до сна еще есть время спланировать завтра
    scheduler.add_job(evening_daily_review, CronTrigger(hour=22, minute=30))
    
    # 2. Еженедельный отчет (Воскресенье, 22:00)
    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=22, minute=0))
    
    scheduler.start()
    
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