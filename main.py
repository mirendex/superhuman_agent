import os
import sys
import asyncio
import logging
import json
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

from src.infrastructure.container import init_container
from src.agents.core_agent import LifeOSAgent
from src.agents.strategist import StrategistAgent
from src.prompts import get_prompt
from src.agents.health_coach import HealthCoachAgent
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

# Регистрация middleware
dp.message.middleware(AccessControlMiddleware())
dp.callback_query.middleware(AccessControlMiddleware())

# Jobstore
jobstores = {
    'default': SQLAlchemyJobStore(url='sqlite:///lifeos_jobs.sqlite')
}
scheduler = AsyncIOScheduler(timezone=USER_TZ, jobstores=jobstores)

# --- Инициализация Dependency Injection Container ---
container = init_container()

# Регистрация сервисов в контейнере
memory = AgentMemory()
strategist = StrategistAgent()
health_coach = HealthCoachAgent()

container.register_bot(bot)
container.register_scheduler(scheduler)
container.register_memory(memory)
container.register_strategist(strategist)
container.register_health_coach(health_coach)
container.register_user(ALLOWED_USER_ID, USER_TZ)

# Инициализация агентов (теперь используют контейнер)
agent = LifeOSAgent(container=container)
nutritionist = NutritionExpert(client=agent.client)

calendar = GoogleCalendarManager()
fit_manager = GoogleFitManager()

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

# --- ПРОГРЕСС-СООБЩЕНИЯ (UX IMPROVEMENT) ---
class ProgressReporter:
    """
    Отправляет промежуточные сообщения о прогрессе для долгих операций.
    Повышает доверие к системе, показывая что бот "думает" над конкретными задачами.
    
    Сообщение создаётся сразу и редактируется по мере выполнения.
    В конце то же сообщение используется для финального ответа.
    """
    def __init__(self, chat_id: int, bot_instance: Bot):
        self.chat_id = chat_id
        self.bot = bot_instance
        self.current_message = None
        self.last_status = ""
    
    async def init_message(self, initial_status: str = "Обрабатываю запрос...", emoji: str = "🔄"):
        """Создаёт начальное сообщение статуса сразу."""
        text = f"{emoji} <i>{initial_status}</i>"
        self.last_status = initial_status
        try:
            self.current_message = await self.bot.send_message(self.chat_id, text)
        except Exception as e:
            logger.warning(f"Progress init error: {e}")
    
    async def send_status(self, status: str, emoji: str = "⏳"):
        """
        Обновляет сообщение со статусом.
        Если сообщение ещё не создано — создаёт его.
        """
        if status == self.last_status:
            return  # Не обновляем если статус не изменился
            
        self.last_status = status
        text = f"{emoji} <i>{status}</i>"
        
        try:
            if self.current_message:
                await self.current_message.edit_text(text)
            else:
                self.current_message = await self.bot.send_message(
                    self.chat_id, text
                )
        except TelegramBadRequest:
            # Сообщение не изменилось или удалено
            pass
        except Exception as e:
            logger.warning(f"Progress reporter error: {e}")
    
    async def finish_with_response(self, response: str, reply_markup=None) -> bool:
        """
        Редактирует прогресс-сообщение, заменяя его на финальный ответ.
        Возвращает True если успешно отредактировано, False если нужно отправить новое.
        """
        if not self.current_message:
            return False
        
        try:
            await self.current_message.edit_text(response, reply_markup=reply_markup)
            return True
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                return True  # Сообщение уже содержит нужный текст
            # Другие ошибки — нужно отправить новое сообщение
            return False
        except Exception as e:
            logger.warning(f"Progress finish error: {e}")
            return False
    
    async def cleanup(self):
        """Удаляет прогресс-сообщение (только для случаев ошибки)."""
        if self.current_message:
            try:
                await self.current_message.delete()
            except:
                pass
        self.current_message = None
        self.last_status = ""

# --- УМНЫЙ ВЕЧЕРНИЙ ЦИКЛ (Без изменений) ---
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
        sleep_raw = await fit_manager.get_last_night_sleep()  # "😴 5ч 30мин..."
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
        recovery_text = await fit_manager.get_recovery_status()
        
        # В. Питание (КБЖУ за сегодня)
        nutrition_summary = await fit_manager.get_today_nutrition_summary()
        
        # Г. Активность
        steps_data = await get_health_data_tool({"metric_type": "steps", "date": "today"})
        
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
        today_calendar = await calendar.list_events(today_str, days=1) 
        tomorrow_calendar = await calendar.list_events(tomorrow_str, days=1)
        
        # Список незавершенных задач
        pending_tasks = tasks_manager.list_tasks({"show_completed": False})
        
        active_goal = memory.get_active_goals_context()
        
        # 4. ФОРМИРОВАНИЕ ПРОМПТА (из YAML с hot-reload)
        prompt = get_prompt(
            "core_agent.evening_daily_review",
            battery_status=battery_status,
            battery_advice=battery_advice,
            sleep_raw=sleep_raw,
            recovery_text=recovery_text,
            nutrition_summary=nutrition_summary,
            steps_data=steps_data,
            today_calendar=today_calendar,
            pending_tasks=pending_tasks,
            tomorrow_str=tomorrow_str,
            tomorrow_calendar=tomorrow_calendar,
            active_goal=active_goal
        )
        
        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"🌙 <b>Вечерний Штаб</b>\n\n{response}")
        
    except Exception as e:
        logger.error(f"Ошибка в evening_daily_review: {e}")

async def weekly_review_job():
    try:
        logger.info("Запуск weekly_review_job...")
        prompt = get_prompt("strategist.weekly_review_system_event")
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
    kb.append([InlineKeyboardButton(text="❌ Отменить создание", callback_data="plan_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_nutrition_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Записать", callback_data="nutri_confirm"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="nutri_cancel")
        ]
    ])

# --- HANDLERS ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    from src.infrastructure.google_auth import GoogleAuthService
    
    # Проверяем статус авторизации
    auth_status = "🟢 Подключен" if not GoogleAuthService.needs_authorization() else "🔴 Требуется /auth"
    
    await message.answer(
        "🚀 <b>LifeOS v3.3</b>\n\n"
        f"<b>Google:</b> {auth_status}\n\n"
        "<b>Команды:</b>\n"
        "/auth — авторизация Google\n"
        "/authstatus — статус подключения\n"
        "/reset — сброс контекста\n\n"
        "Просто напиши мне что нужно сделать!"
    )

@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    response = await agent.run("/reset")
    await message.answer(response)


# --- GOOGLE OAUTH HEADLESS FLOW ---
@dp.message(Command("auth"))
async def cmd_auth(message: types.Message):
    """
    Запускает процесс авторизации Google OAuth.
    Генерирует ссылку для авторизации на сервере без GUI.
    """
    from src.infrastructure.google_auth import GoogleAuthService
    
    # Проверяем, нужна ли вообще авторизация
    if not GoogleAuthService.needs_authorization():
        await message.answer("✅ Google авторизация уже активна! Всё работает.")
        return
    
    # Генерируем URL
    auth_url = GoogleAuthService.generate_auth_url()
    
    if not auth_url:
        await message.answer(
            "❌ Не удалось сгенерировать ссылку.\n\n"
            "Убедись, что файл <code>credentials.json</code> загружен на сервер."
        )
        return
    
    await message.answer(
        "🔐 <b>Авторизация Google</b>\n\n"
        "1️⃣ Перейди по ссылке ниже\n"
        "2️⃣ Войди в свой Google аккаунт\n"
        "3️⃣ Разреши доступ приложению\n"
        "4️⃣ Скопируй полученный код\n"
        "5️⃣ Отправь код мне командой:\n"
        "<code>/authcode КОД</code>\n\n"
        f"🔗 <a href=\"{auth_url}\">Открыть страницу авторизации</a>\n\n"
        "⚠️ Ссылка действительна для одной попытки.",
        disable_web_page_preview=True
    )


@dp.message(Command("authcode"))
async def cmd_authcode(message: types.Message):
    """
    Принимает код авторизации от пользователя и обменивает на токен.
    Использование: /authcode YOUR_CODE_HERE
    """
    from src.infrastructure.google_auth import GoogleAuthService
    
    # Проверяем, есть ли ожидающий flow
    if not GoogleAuthService.has_pending_auth():
        await message.answer(
            "⚠️ Нет активного запроса авторизации.\n\n"
            "Сначала выполни команду /auth чтобы получить ссылку."
        )
        return
    
    # Извлекаем код из сообщения
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "❌ Код не указан.\n\n"
            "Используй: <code>/authcode ТВОЙ_КОД</code>"
        )
        return
    
    auth_code = parts[1].strip()
    
    # Показываем, что обрабатываем
    status_msg = await message.answer("⏳ Проверяю код...")
    
    # Обмениваем код на токен
    success = GoogleAuthService.exchange_auth_code(auth_code)
    
    if success:
        await status_msg.edit_text(
            "✅ <b>Авторизация успешна!</b>\n\n"
            "Теперь у меня есть доступ к:\n"
            "• 📅 Google Calendar\n"
            "• 💪 Google Fit\n"
            "• ✅ Google Tasks\n\n"
            "Можешь использовать все функции бота!"
        )
    else:
        await status_msg.edit_text(
            "❌ <b>Неверный или устаревший код.</b>\n\n"
            "Попробуй снова:\n"
            "1. Выполни /auth\n"
            "2. Перейди по новой ссылке\n"
            "3. Отправь свежий код"
        )


@dp.message(Command("authstatus"))
async def cmd_authstatus(message: types.Message):
    """Проверяет статус авторизации Google."""
    from src.infrastructure.google_auth import GoogleAuthService
    
    if GoogleAuthService.needs_authorization():
        pending = " (ожидается код)" if GoogleAuthService.has_pending_auth() else ""
        await message.answer(
            f"🔴 <b>Не авторизован</b>{pending}\n\n"
            "Выполни /auth для начала авторизации."
        )
    else:
        await message.answer(
            "🟢 <b>Авторизация активна</b>\n\n"
            "Google Calendar, Fit и Tasks доступны."
        )

# --- PLAN CALLBACKS ---
@dp.callback_query(F.data.startswith("plan_"))
async def handle_planning_callbacks(callback: CallbackQuery):
    # ... (код функции без изменений) ...
    pass

# --- NUTRITION CALLBACKS (ОБРАБОТКА КНОПОК ЕДЫ) ---
@dp.callback_query(F.data.startswith("nutri_"))
async def handle_nutrition_callbacks(callback: CallbackQuery):
    action = callback.data.split("_")[1]
    user_id = callback.from_user.id
    
    if action == "cancel":
        await memory.delete_pending_nutrition(user_id)
        await callback.message.edit_text("❌ Запись отменена.", reply_markup=None)
        await callback.answer("Отменено")
        
    elif action == "confirm":
        data = await memory.pop_pending_nutrition(user_id)
        if not data:
            await callback.answer("⚠️ Данные устарели, отправь фото снова", show_alert=True)
            await callback.message.edit_reply_markup(reply_markup=None)
            return

        await callback.answer("Записываю...")
        
        # 1. Запись в Google Fit
        log_result = log_nutrition_tool(data)
        
        # 2. Обновляем сообщение: убираем кнопки и ставим галочку
        # Берем текст из HTML (без разметки кнопок)
        original_text = callback.message.html_text or callback.message.text
        # Удаляем призыв "Записать в журнал?" если он был в конце
        original_text = original_text.replace("📝 <b>Записать в журнал?</b>", "")
        
        final_text = f"{original_text}\n\n✅ <b>Записано в Google Fit</b>"
        
        try:
            await callback.message.edit_text(final_text, parse_mode="HTML", reply_markup=None)
        except Exception as e:
            logger.error(f"Edit msg error: {e}")
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer(f"✅ Записано: {data['food_item_name']}")

@dp.message(F.document)
async def handle_token_upload(message: types.Message):
    """Обработчик загрузки token.json/credentials.json через Telegram."""
    # Проверка имени файла
    if message.document.file_name not in ["token.json", "credentials.json"]:
        await message.answer("⚠️ Я принимаю только файлы 'token.json' или 'credentials.json' для авторизации.")
        return

    # Скачиваем файл
    file_id = message.document.file_id
    file = await bot.get_file(file_id)
    file_path = file.file_path
    
    destination = message.document.file_name  # Сохраняем в корень (token.json)
    await bot.download_file(file_path, destination)
    
    # Сбрасываем кэш авторизации
    from src.infrastructure.google_auth import GoogleAuthService
    GoogleAuthService.invalidate_credentials()
    
    await message.answer(f"✅ Файл <b>{destination}</b> получен и сохранен! Попробуй выполнить команду, требующую Google API.")


@dp.message(F.photo)
async def handle_photo(message: types.Message):
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        # 1. Анализ Vision
        user_caption = message.caption or ""
        analysis_json = await nutritionist.analyze_food(file_content.read(), user_caption)
        analysis = json.loads(analysis_json)
        
        dish_name = analysis.get('dish_name', 'Неизвестное блюдо')
        calories = analysis.get('calories', 0)
        portion_grams = analysis.get('portion_grams', 0)
        
        # 2. Получаем контекст (что уже съели)
        today_summary = await fit_manager.get_today_nutrition_summary()
        
        # 3. Сохраняем в базу данных (вместо in-memory dict)
        nutrition_data = {
            "food_item_name": dish_name,
            "calories": calories,
            "protein": analysis.get('protein', 0),
            "fat": analysis.get('fat', 0),
            "carbs": analysis.get('carbs', 0),
            "meal_type": analysis.get('meal_type', 'unknown')
        }
        await memory.save_pending_nutrition(message.from_user.id, nutrition_data)
        
        # 4. Генерируем совет НАПРЯМУЮ ЧЕРЕЗ CLIENT (минуя логику агента и тулы)
        # Это гарантирует, что агент не вызовет log_nutrition сам.
        
        system_msg = {
            "role": "system",
            "content": (
                "Ты — опытный нутрициолог LifeOS. Твоя задача — дать краткий совет (1-2 предложения) перед приемом пищи."
                "Будь объективен. Если это вредно — скажи мягко, но честно."
            )
        }
        
        user_msg = {
            "role": "user",
            "content": (
                f"Я хочу съесть: {dish_name} ({calories} ккал, Б{nutrition_data['protein']} Ж{nutrition_data['fat']} У{nutrition_data['carbs']}).\n"
                f"Сегодня уже съедено: {today_summary}.\n\n"
                f"Дай совет: вписывается ли это в рацион? На что обратить внимание?"
            )
        }
        
        # Прямой вызов без инструментов
        llm_response = await agent.client.chat.completions.create(
            model=agent.model,
            messages=[system_msg, user_msg],
            max_tokens=200
        )
        advice = llm_response.choices[0].message.content.strip()
        
        # 5. Формируем ответ
        kbju_text = (
            f"⚖️ <b>{portion_grams}</b> г\n"
            f"🔥 <b>{calories}</b> ккал\n"
            f"🥩 Б: {nutrition_data['protein']}г | 🧈 Ж: {nutrition_data['fat']}г | 🍞 У: {nutrition_data['carbs']}г"
        )
        
        response = (
            f"🍽 <b>{dish_name}</b>\n"
            f"{kbju_text}\n\n"
            f"💡 <i>{advice}</i>\n\n"
            f"📝 <b>Записать в журнал?</b>"
        )
        
        await msg.edit_text(response, reply_markup=get_nutrition_keyboard())
        
    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text(f"⚠️ Ошибка обработки фото: {e}")
    finally:
        typing_task.cancel()

@dp.message(F.text)
async def handle_text(message: types.Message):
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    progress = ProgressReporter(message.chat.id, bot)
    
    try:
        # Сразу создаём сообщение со статусом
        await progress.init_message("Обрабатываю запрос...", "🔄")
        
        # Передаём progress reporter в агента для долгих операций
        response = await agent.run(message.text, progress_callback=progress.send_status)
        
        current_phase = await memory.get_planning_phase()
        keyboard = None
        if current_phase != "IDLE":
            show_approve_button = (current_phase != "PHASE_0_INTERVIEW")
            keyboard = get_planning_keyboard(show_approve=show_approve_button)
        
        # Редактируем прогресс-сообщение, заменяя на финальный ответ
        edited = await progress.finish_with_response(response, reply_markup=keyboard)
        
        if not edited:
            # Если редактирование не удалось — отправляем новое сообщение
            try:
                await message.answer(response, reply_markup=keyboard)
            except TelegramBadRequest as e:
                if "can't parse entities" in str(e).lower():
                    logger.warning(f"HTML parse error, sending plain text: {e}")
                    plain_text = LifeOSAgent.strip_html(response)
                    await message.answer(plain_text, parse_mode=None, reply_markup=keyboard)
                else:
                    raise
        
        # 🔄 Фоновое сжатие истории (ПОСЛЕ ответа пользователю)
        # Не блокирует UX - выполняется асинхронно
        asyncio.create_task(agent.schedule_background_compression())
                    
    except Exception as e:
        logger.error(f"Text error: {e}")
        await progress.cleanup()
        try:
            await message.answer(f"⚠️ Ошибка: {e}", parse_mode=None)
        except:
            pass
    finally:
        typing_task.cancel()

async def main():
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