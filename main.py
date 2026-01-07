import os
import sys
import asyncio
import logging
import pendulum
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
from src.tools.health_tools import get_health_data_tool, GoogleFitManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = str(os.getenv("ALLOWED_USER_ID"))
USER_TZ = os.getenv("USER_TIMEZONE", "Europe/Berlin")

# Инициализация бота
bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()

# Инициализация агентов
agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)
scheduler = AsyncIOScheduler(timezone=USER_TZ)
memory = AgentMemory()
calendar = GoogleCalendarManager()

# --- ФОНОВАЯ ЗАДАЧА "ПЕЧАТАЕТ..." ---
async def _keep_typing(chat_id: int):
    """Показывает статус 'typing' пока агент думает."""
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4.0)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"Error in keep_typing: {e}")

# --- УМНЫЙ ВЕЧЕРНИЙ ЦИКЛ (С БИОМЕТРИЕЙ) ---
async def evening_daily_review():
    """
    Автоматическое вечернее ревью (22:30).
    Учитывает: Пульс, Активность, Цель (Набор/Похудение), Календарь.
    """
    try:
        logger.info("Запуск evening_daily_review...")
        
        now = pendulum.now(USER_TZ)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        # 1. Сбор АВТОМАТИЧЕСКИХ данных
        fit_manager = GoogleFitManager()
        
        # Шаги/Активность за сегодня
        steps_data = get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        # Активные калории (важно для набора массы)
        now_ts = int(now.timestamp() * 1000)
        start_day_ts = int(now.start_of('day').timestamp() * 1000)
        active_cals = fit_manager.get_calories_expended(start_day_ts, now_ts)
        
        # 🔥 БИОМЕТРИЯ (Recovery) - Пульс и Стресс
        recovery_raw = fit_manager.get_recovery_status()
        if "|" in recovery_raw:
            recovery_text, energy_tag, advice = recovery_raw.split("|")
        else:
            recovery_text, energy_tag, advice = recovery_raw, "UNKNOWN", ""

        # Календарь и Цель
        today_calendar = calendar.list_events(today_str, days=1) 
        tomorrow_calendar = calendar.list_events(tomorrow_str, days=1)
        active_goal = memory.get_active_goals_context()
        
        # 2. Умный Промпт (Адаптация под Набор/Сушку)
        prompt = (
            f"SYSTEM_EVENT: Evening Bio-Review.\n\n"
            f"🏥 **БИОМЕТРИЯ (Galaxy Watch)**:\n"
            f"- {recovery_text}\n"
            f"- {advice}\n"
            f"- Активность: {steps_data} ({active_cals} активных ккал)\n\n"
            f"🎯 ЦЕЛЬ ПОЛЬЗОВАТЕЛЯ: {active_goal}\n"
            f"(Внимательно: это Набор массы или Похудение? От этого зависят советы!)\n\n"
            f"📅 РАСПИСАНИЕ:\n"
            f"- Было сегодня: {today_calendar}\n"
            f"- План на завтра: {tomorrow_calendar}\n\n"
            f"ТВОЯ ЗАДАЧА (АВТО-КОРРЕКЦИЯ):\n"
            f"1. **Анализ Энергии и Цели:**\n"
            f"   - Если цель НАБОР МАССЫ: Проверь, достаточно ли было активности и еды? Если High Energy — завтра нужен спорт.\n"
            f"   - Если цель ПОХУДЕНИЕ: Хвали за активность, ругай за пропуски.\n"
            f"   - Если Low Energy (высокий пульс) -> СНИЖАЙ нагрузку на завтра, независимо от цели.\n"
            f"2. **Долги:** Если в расписании остались невыполненные задачи, предложи перенести.\n"
            f"3. **Итог:** Подведи итог дня. Не спрашивай 'как ты', ты видишь это по пульсу.\n"
        )
        
        # Отправляем в чат (Core Agent сам классифицирует это как системное событие)
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌙 <b>Вечерний Био-Брифинг</b>\n\n{response}")
        
    except Exception as e:
        logger.error(f"Ошибка в evening_daily_review: {e}")

async def weekly_review_job():
    """Еженедельное подведение итогов (Воскресенье)."""
    try:
        logger.info("Запуск weekly_review_job...")
        prompt = "SYSTEM_EVENT: Weekly Review. Вызови perform_weekly_review_tool и подведи итоги."
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"📊 <b>Итоги недели</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка в weekly_review_job: {e}")

# --- HANDLERS ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    if str(message.from_user.id) != ALLOWED_USER_ID: return
    await message.answer(
        "🚀 <b>LifeOS v3.1 (Bio-Integrated)</b>\n\n"
        "• <b>Galaxy Watch:</b> Пульс, Стресс, Вес подключены.\n"
        "• <b>Режимы:</b> Понимаю разницу между набором массы и сушкой.\n"
        "• <b>Вечерний брифинг:</b> Теперь автоматический в 22:30."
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
        # Скачиваем фото
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        # Vision Model анализирует состав
        analysis_json = await nutritionist.analyze_food(file_content.read())
        
        # Agent решает, что делать (HealthCoach проверит бюджет)
        prompt = f"SYSTEM_EVENT: Фото еды. Анализ: {analysis_json}. Запиши это (log_nutrition) и дай совет с учетом моей цели (Набор/Похудение)."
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
        response = await agent.run(message.text)
        await message.answer(response)
    except Exception as e:
        logger.error(f"Text error: {e}")
        await message.answer(f"⚠️ <b>Ошибка:</b> {e}")
    finally:
        typing_task.cancel()

async def main():
    # Настройка расписания
    scheduler.add_job(evening_daily_review, CronTrigger(hour=22, minute=30))
    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=22, minute=0))
    scheduler.start()
    
    logger.info("LifeOS Bio-Bot запущен...")
    
    # Удаляем вебхук и запускаем поллинг
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    # Фикс для Windows (если запускаете на локальной машине)
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")