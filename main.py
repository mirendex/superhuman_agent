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
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.exceptions import TelegramBadRequest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

from src.agents.core_agent import LifeOSAgent
from src.tools.nutrition_tools import NutritionExpert
from src.tools.calendar_tools import GoogleCalendarManager
from src.tools.notification_tools import init_notification_system
from src.database.memory import AgentMemory
from src.tools.health_tools import get_health_data_tool, GoogleFitManager, log_nutrition_tool
from src.infrastructure.middlewares import AccessControlMiddleware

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

# Регистрация middleware (защита от неавторизованных пользователей)
dp.message.middleware(AccessControlMiddleware())
dp.callback_query.middleware(AccessControlMiddleware())

# Инициализация агентов
agent = LifeOSAgent()
nutritionist = NutritionExpert(client=agent.client)

# Persistent jobstore для напоминаний (переживает перезапуск бота)
jobstores = {
    'default': SQLAlchemyJobStore(url='sqlite:///lifeos_jobs.sqlite')
}
scheduler = AsyncIOScheduler(timezone=USER_TZ, jobstores=jobstores)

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

# --- УМНЫЙ ВЕЧЕРНИЙ ЦИКЛ ---
async def evening_daily_review():
    try:
        logger.info("Запуск evening_daily_review...")
        
        now = pendulum.now(USER_TZ)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        fit_manager = GoogleFitManager()
        steps_data = get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        now_ts = int(now.timestamp() * 1000)
        start_day_ts = int(now.start_of('day').timestamp() * 1000)
        active_cals = fit_manager.get_calories_expended(start_day_ts, now_ts)
        
        recovery_raw = fit_manager.get_recovery_status()
        if "|" in recovery_raw:
            recovery_text, energy_tag, advice = recovery_raw.split("|")
        else:
            recovery_text, energy_tag, advice = recovery_raw, "UNKNOWN", ""

        today_calendar = calendar.list_events(today_str, days=1) 
        tomorrow_calendar = calendar.list_events(tomorrow_str, days=1)
        active_goal = memory.get_active_goals_context()
        
        prompt = (
            f"SYSTEM_EVENT: Evening Bio-Review.\n\n"
            f"🏥 **БИОМЕТРИЯ (Galaxy Watch)**:\n"
            f"- {recovery_text}\n"
            f"- {advice}\n"
            f"- Активность: {steps_data} ({active_cals} активных ккал)\n\n"
            f"🎯 ЦЕЛИ ПОЛЬЗОВАТЕЛЯ: {active_goal}\n"
            f"📅 РАСПИСАНИЕ:\n"
            f"- Было сегодня: {today_calendar}\n"
            f"- План на завтра: {tomorrow_calendar}\n\n"
            f"ТВОЯ ЗАДАЧА (АВТО-КОРРЕКЦИЯ):\n"
            f"1. **Анализ Энергии:** Если Low Energy -> СНИЖАЙ нагрузку на завтра.\n"
            f"2. **Долги:** Если в расписании остались невыполненные задачи, предложи перенести.\n"
            f"3. **Итог:** Подведи итог дня.\n"
        )
        
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌙 <b>Вечерний Био-Брифинг</b>\n\n{response}")
        
    except Exception as e:
        logger.error(f"Ошибка в evening_daily_review: {e}")

async def weekly_review_job():
    try:
        logger.info("Запуск weekly_review_job...")
        prompt = "SYSTEM_EVENT: Weekly Review. Вызови perform_weekly_review_tool и подведи итоги."
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"📊 <b>Итоги недели</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка в weekly_review_job: {e}")

# --- КЛАВИАТУРЫ (ИСПРАВЛЕНО) ---
def get_planning_keyboard(show_approve=True):
    """
    Клавиатура для этапов планирования.
    :param show_approve: Если False, показывает только кнопку Отмены (для фазы интервью).
    """
    kb = []
    if show_approve:
        kb.append([InlineKeyboardButton(text="✅ Утвердить", callback_data="plan_approve")])
    
    # Кнопка отмены должна быть доступна всегда, если идет планирование
    kb.append([InlineKeyboardButton(text="❌ Отменить создание", callback_data="plan_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

# --- HANDLERS ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    await message.answer(
        "🚀 <b>LifeOS v3.2 (Strategy Update)</b>\n\n"
        "• <b>Auto-Health:</b> Сам считаю BMI и выбираю режим (Набор/Сушка/Норма).\n"
        "• <b>Интерактив:</b> Кнопки подтверждения при планировании."
    )

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    response = await agent.run("/reset")
    await message.answer(response)

@dp.callback_query(F.data.startswith("plan_"))
async def handle_planning_callbacks(callback: CallbackQuery):
    action = callback.data.split("_")[1]  # approve / cancel
    await callback.answer()
    
    if action == "cancel":
        # Сброс сессии планирования
        # Это вернет сообщение "Создание отменено" и сбросит фазу в IDLE
        response = await agent.run("/reset_planning") 
        await callback.message.edit_text(f"🚫 {response}", reply_markup=None)
    
    elif action == "approve":
        await callback.message.edit_reply_markup(reply_markup=None)
        msg = await callback.message.answer("⏳ Фиксирую...")
        
        # Сигнал агенту
        response = await agent.run("APPROVE_CURRENT_STAGE")
        
        # Проверяем, нужно ли снова показать кнопки
        # Логика теперь в handle_text, но здесь тоже можно продублировать или упростить
        # (Так как approve вызывает генерацию следующего шага, там тоже нужны кнопки)
        
        # Проверяем, не закончилось ли планирование (IDLE)
        current_phase = memory.get_planning_phase()
        keyboard = None
        
        if current_phase != "IDLE":
             triggers = ["Утверждаем", "утверждаем", "Таймлайн устраивает?", "скажешь?", "сохраняй"]
             is_ready_for_approval = any(t in response for t in triggers)
             keyboard = get_planning_keyboard(show_approve=is_ready_for_approval)
        
        await msg.edit_text(response, reply_markup=keyboard)

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        # 1. Анализ фото
        import json
        analysis_json = await nutritionist.analyze_food(file_content.read())
        analysis = json.loads(analysis_json)
        
        # 2. Показываем КБЖУ + статус "Записываю..."
        kbju_text = (
            f"📊 <b>{analysis.get('calories', 0)}</b> ккал | "
            f"Б: {analysis.get('protein', 0)} | "
            f"Ж: {analysis.get('fat', 0)} | "
            f"У: {analysis.get('carbs', 0)}"
        )
        await msg.edit_text(f"{kbju_text}\n⏳ <i>Записываю в Google Fit...</i>")
        
        # 3. Запись в Google Fit
        log_nutrition_tool({
            "food_item_name": analysis.get('dish_name', 'Блюдо'),
            "calories": analysis.get('calories', 0),
            "protein": analysis.get('protein', 0),
            "fat": analysis.get('fat', 0),
            "carbs": analysis.get('carbs', 0)
        })
        
        # 4. Обновляем статус на "Записано" + получаем комментарий
        prompt = f"SYSTEM_EVENT: Еда записана. Блюдо: {analysis.get('dish_name')}. КБЖУ: {analysis.get('calories')} ккал, Б:{analysis.get('protein')}, Ж:{analysis.get('fat')}, У:{analysis.get('carbs')}. Дай ТОЛЬКО 1 предложение-комментарий (вписывается ли в режим дня). НЕ повторяй КБЖУ."
        comment = await agent.run(prompt)
        
        response = f"{kbju_text}\n✅ Записано в Google Fit\n\n💬 {comment}"
        await msg.edit_text(response)
    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text(f"⚠️ Ошибка: {e}")
    finally:
        typing_task.cancel()

@dp.message(F.text)
async def handle_text(message: types.Message):
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    try:
        response = await agent.run(message.text)
        
        # ЛОГИКА ОТОБРАЖЕНИЯ КНОПОК
        current_phase = memory.get_planning_phase()
        keyboard = None
        
        if current_phase != "IDLE":
            # Логика:
            # 1. Кнопка "Отмена" есть всегда (вшита внутри get_planning_keyboard)
            # 2. Кнопка "Утвердить" показывается ВСЕГДА, кроме фазы интервью (PHASE_0)
            
            show_approve_button = (current_phase != "PHASE_0_INTERVIEW")
            
            keyboard = get_planning_keyboard(show_approve=show_approve_button)
            
        try:
            await message.answer(response, reply_markup=keyboard)
        except TelegramBadRequest as e:
            if "can't parse entities" in str(e).lower():
                # HTML разметка сломана — отправляем как plain text
                logger.warning(f"HTML parse error, sending plain text: {e}")
                plain_text = LifeOSAgent.strip_html(response)
                await message.answer(plain_text, parse_mode=None, reply_markup=keyboard)
            else:
                raise
    except Exception as e:
        logger.error(f"Text error: {e}")
        try:
            await message.answer(f"⚠️ Ошибка: {e}", parse_mode=None)
        except:
            pass
    finally:
        typing_task.cancel()

async def main():
    # Инициализация системы проактивных уведомлений
    init_notification_system(scheduler, bot, ALLOWED_USER_ID)
    
    # Cron jobs с replace_existing=True (избегаем дублирования при перезапуске)
    scheduler.add_job(
        evening_daily_review, 
        CronTrigger(hour=22, minute=30), 
        id="daily_review",
        replace_existing=True
    )
    scheduler.add_job(
        weekly_review_job, 
        CronTrigger(day_of_week='sun', hour=22, minute=0),
        id="weekly_review",
        replace_existing=True
    )
    scheduler.start()
    
    logger.info("LifeOS Bio-Bot запущен...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")