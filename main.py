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
from src.tools.calendar_tools import GoogleCalendarManager, GoogleTasksManager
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
        logger.info("Запуск Smart Evening Review...")
        
        now = pendulum.now(USER_TZ)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        fit_manager = GoogleFitManager()
        tasks_manager = GoogleTasksManager()
        
        # 1. СБОР ФИЗИОЛОГИИ (5 метрик)
        # А. Сон (самое важное)
        sleep_raw = fit_manager.get_last_night_sleep()  # "😴 5ч 30мин..."
        sleep_hours = 0
        if "ч" in sleep_raw:
            try:
                # Простой парсинг: ищем число перед "ч"
                parts = sleep_raw.split("ч")
                # Берем последнее слово в части ПЕРЕД "ч" (это число часов)
                sleep_hours = int(parts[0].split()[-1])
            except:
                sleep_hours = 7  # Fallback если формат странный
        
        # Б. Пульс
        recovery_text = fit_manager.get_recovery_status()
        
        # В. Питание (КБЖУ за сегодня)
        nutrition_summary = fit_manager.get_today_nutrition_summary()
        
        # Г. Активность
        steps_data = get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        # 2. РАСЧЕТ "BODY BATTERY" (Приоритет: Сон -> Пульс)
        battery_status = "🔋 NORMAL"
        battery_advice = ""
        
        if sleep_hours < 5:
            battery_status = "🪫 CRITICAL LOW"
            battery_advice = "Критический недосып. Завтра только самое важное. Спать СЕЙЧАС."
        elif sleep_hours < 6.5:
            battery_status = "🔋 LOW CHARGE"
            battery_advice = "Дефицит сна. Снизь когнитивную нагрузку."
        elif "повышен" in recovery_text:  # Смотрим текст из health_tools
            battery_status = "⚠️ STRESSED"
            battery_advice = "Сон в норме, но пульс высокий. Организм борется со стрессом или болезнью."
        elif "ниже нормы" in recovery_text:
            battery_status = "⚡ HIGH CHARGE"
            battery_advice = "Отличное восстановление. Можно брать сложные задачи."

        # 3. СБОР ЗАДАЧ И КАЛЕНДАРЯ
        today_calendar = calendar.list_events(today_str, days=1) 
        tomorrow_calendar = calendar.list_events(tomorrow_str, days=1)
        
        # Список незавершенных задач
        pending_tasks = tasks_manager.list_tasks({"show_completed": False})
        
        active_goal = memory.get_active_goals_context()
        
        # 4. ФОРМИРОВАНИЕ ПРОМПТА (Executive Assistant Mode)
        prompt = (
            f"SYSTEM_EVENT: Evening Executive Briefing.\n\n"
            f"🏥 **ФИЗИОЛОГИЯ СЕГОДНЯ**:\n"
            f"• Статус системы: {battery_status}\n"
            f"• Совет алгоритма: {battery_advice}\n"
            f"• 💤 Сон: {sleep_raw}\n"
            f"• ❤️ {recovery_text}\n"
            f"• 🍽 Питание: {nutrition_summary}\n"
            f"• 👣 Активность: {steps_data}\n\n"
            f"📋 **ПРОДУКТИВНОСТЬ**:\n"
            f"• Календарь (прошло): {today_calendar}\n"
            f"• ⚠️ ЗАДАЧИ (Backlog): \n{pending_tasks}\n\n"
            f"🔮 **ПЛАН НА ЗАВТРА ({tomorrow_str})**:\n"
            f"{tomorrow_calendar}\n\n"
            f"🎯 КОНТЕКСТ ЦЕЛЕЙ: {active_goal}\n\n"
            f"👑 **ТВОЯ ЗАДАЧА (Executive Assistant)**:\n"
            f"Подведи итоги и жестко оптимизируй завтрашний день. НЕ ЗАДАВАЙ ВОПРОСОВ.\n"
            f"Структура ответа:\n"
            f"1. **Анализ Дня (Кратко)**: Свяжи еду, сон и активность. (Например: 'Мало спал, но хорошо ел' или 'Много шагов, нужен отдых').\n"
            f"2. **Вердикт по Энергии**: Повтори статус ({battery_status}) и скажи, как это влияет на планы.\n"
            f"3. **Зачистка Хвостов**: Посмотри на Backlog. Напиши конкретно: 'Задачу X переносим на завтра на утро', 'Задачу Y удаляем/в долгий ящик'.\n"
            f"4. **Оптимизация Завтра**: Найди конфликты или окна в календаре завтра. Если статус LOW — предложи отменить встречу. Если HIGH — добавь спорт/задачу.\n"
            f"5. **Логистика**: 1-2 пункта подготовки (собрать сумку, разморозить еду, поставить будильник).\n"
        )
        
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌙 <b>Вечерний Штаб</b>\n\n{response}")
        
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
        "🚀 <b>LifeOS v3.3</b>\n\n"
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
        
        # Получаем название блюда
        dish_name = analysis.get('dish_name', 'Неизвестное блюдо')
        
        # 2. Формируем текст КБЖУ
        kbju_text = (
            f"📊 <b>{analysis.get('calories', 0)}</b> ккал | "
            f"Б: {analysis.get('protein', 0)} | "
            f"Ж: {analysis.get('fat', 0)} | "
            f"У: {analysis.get('carbs', 0)}"
        )
        await msg.edit_text(f"🍽 <b>{dish_name}</b>\n{kbju_text}\n⏳ <i>Записываю в Google Fit...</i>")
        
        # 3. Запись в Google Fit
        log_nutrition_tool({
            "food_item_name": dish_name,
            "calories": analysis.get('calories', 0),
            "protein": analysis.get('protein', 0),
            "fat": analysis.get('fat', 0),
            "carbs": analysis.get('carbs', 0)
        })
        
        # 4. Обновляем статус на "Записано" + получаем комментарий
        prompt = f"SYSTEM_EVENT: Еда записана. Блюдо: {dish_name}. КБЖУ: {analysis.get('calories')} ккал, Б:{analysis.get('protein')}, Ж:{analysis.get('fat')}, У:{analysis.get('carbs')}. Дай ТОЛЬКО 1 предложение-комментарий (вписывается ли в режим дня). НЕ повторяй КБЖУ."
        comment = await agent.run(prompt)
        
        # Формируем итоговое сообщение с Названием
        response = f"🍽 <b>{dish_name}</b>\n{kbju_text}\n✅ Записано в Google Fit\n\n💬 {comment}"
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