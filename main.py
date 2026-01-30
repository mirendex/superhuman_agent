import os
import sys
import asyncio
import logging
import json
import pendulum
import re
from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, CommandStart
from aiogram.client.default import DefaultBotProperties 
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.exceptions import TelegramBadRequest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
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
from src.tools.executor import ToolExecutionResult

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
container.register_core_agent(agent)  # <--- Регистрация агента в контейнере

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

# --- УМНЫЙ ВЕЧЕРНИЙ ЦИКЛ ---
async def evening_daily_review():
    try:
        logger.info("Запуск Smart Evening Review...")
        
        now = pendulum.now(USER_TZ)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        fit_manager = GoogleFitManager()
        tasks_manager = GoogleTasksManager()
        
        # 1. СБОР ФИЗИОЛОГИИ
        sleep_raw = await fit_manager.get_last_night_sleep()
        sleep_hours = 0
        if "ч" in sleep_raw:
            try:
                parts = sleep_raw.split("ч")
                sleep_hours = int(parts[0].split()[-1])
            except:
                sleep_hours = 7
        
        recovery_text = await fit_manager.get_recovery_status()
        nutrition_summary = await fit_manager.get_today_nutrition_summary()
        steps_data = await get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        # 2. РАСЧЕТ "BODY BATTERY"
        battery_status = "🔋 NORMAL"
        battery_advice = ""
        
        if sleep_hours < 5:
            battery_status = "🪫 CRITICAL LOW"
            battery_advice = "Критический недосып. Завтра только самое важное. Спать СЕЙЧАС."
        elif sleep_hours < 6.5:
            battery_status = "🔋 LOW CHARGE"
            battery_advice = "Дефицит сна. Снизь когнитивную нагрузку."
        elif "повышен" in recovery_text:
            battery_status = "⚠️ STRESSED"
            battery_advice = "Сон в норме, но пульс высокий. Организм борется со стрессом или болезнью."
        elif "ниже нормы" in recovery_text:
            battery_status = "⚡ HIGH CHARGE"
            battery_advice = "Отличное восстановление. Можно брать сложные задачи."

        # 3. СБОР ЗАДАЧ И КАЛЕНДАРЯ
        today_calendar = await calendar.list_events(today_str, days=1) 
        tomorrow_calendar = await calendar.list_events(tomorrow_str, days=1)
        pending_tasks = tasks_manager.list_tasks({"show_completed": False})
        active_goal = memory.get_active_goals_context()
        
        # 4. ФОРМИРОВАНИЕ ПРОМПТА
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

# --- ДИНАМИЧЕСКАЯ УТРЕННЯЯ МОТИВАЦИЯ ---

async def send_motivation_now(event_name: str):
    """
    ИСПОЛНИТЕЛЬ: Запускается в точное время события.
    """
    try:
        now = pendulum.now(USER_TZ)
        active_goal = await memory.get_active_goals_context()
        today_events = await calendar.list_events(now.to_date_string(), days=1)

        prompt = get_prompt(
            "core_agent.morning_motivation",
            current_time=now.format('HH:mm'),
            first_event_time=now.format('HH:mm'), # Событие происходит прямо сейчас
            first_event_name=event_name,
            active_goal=active_goal,
            today_events=today_events
        )

        response = await agent.run(prompt)
        await bot.send_message(ALLOWED_USER_ID, f"☀️ <b>Доброе утро!</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка отправки мотивации: {e}")

async def plan_morning_motivation():
    """
    ПЛАНИРОВЩИК: Запускается в 04:00.
    Ищет первое событие (05:00-08:00) и ставит таймер.
    """
    try:
        logger.info("📅 Планирование утреннего подъёма...")
        now = pendulum.now(USER_TZ)
        
        # Окно поиска: 05:00 - 08:00
        search_start = now.replace(hour=5, minute=0, second=0, microsecond=0)
        search_end = now.replace(hour=8, minute=0, second=0, microsecond=0)
        
        # Получаем точные данные событий
        raw_events = await calendar._get_raw_events(search_start, search_end)
        
        target_event = None
        target_time = None
        
        for event in raw_events:
            if 'dateTime' not in event.get('start', {}): continue
                
            summary = event.get('summary', '').lower()
            if 'сон' in summary or 'sleep' in summary: continue
                
            start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(USER_TZ)
            
            # Если событие в целевом окне
            if search_start <= start_dt <= search_end:
                # Ищем самое раннее
                if target_time is None or start_dt < target_time:
                    target_time = start_dt
                    target_event = event.get('summary', 'Ранний подъём')

        if target_time:
            logger.info(f"⏰ Найдено событие '{target_event}' на {target_time.format('HH:mm')}. Ставлю таймер.")
            
            # Ставим одноразовую задачу на точное время
            scheduler.add_job(
                send_motivation_now,
                trigger=DateTrigger(run_date=target_time),
                args=[target_event],
                id="dynamic_morning_wakeup",
                replace_existing=True
            )
        else:
            logger.info("🔕 В промежуток 05:00-08:00 событий нет. Мотивация не запланирована.")
            
    except Exception as e:
        logger.error(f"Ошибка планирования мотивации: {e}")

# --- КЛАВИАТУРЫ ---
def get_planning_keyboard(show_approve=True):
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

def get_confirmation_keyboard(action_id: int):
    """Клавиатура для подтверждения опасного действия."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"confirm_act_{action_id}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"cancel_act_{action_id}")
        ]
    ])

# --- HANDLERS ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    from src.infrastructure.google_auth import GoogleAuthService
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

@dp.message(Command("auth"))
async def cmd_auth(message: types.Message):
    from src.infrastructure.google_auth import GoogleAuthService
    if not GoogleAuthService.needs_authorization():
        await message.answer("✅ Google авторизация уже активна! Всё работает.")
        return
    auth_url = GoogleAuthService.generate_auth_url()
    if not auth_url:
        await message.answer("❌ Не удалось сгенерировать ссылку. Проверь credentials.json.")
        return
    await message.answer(
        "🔐 <b>Авторизация Google</b>\n\n"
        "1️⃣ Перейди по ссылке ниже\n"
        "2️⃣ Войди в свой Google аккаунт\n"
        "3️⃣ Разреши доступ приложению\n"
        "4️⃣ Скопируй полученный код\n"
        "5️⃣ Отправь код мне командой:\n"
        "<code>/authcode КОД</code>\n\n"
        f"🔗 <a href=\"{auth_url}\">Открыть страницу авторизации</a>",
        disable_web_page_preview=True
    )

@dp.message(Command("authcode"))
async def cmd_authcode(message: types.Message):
    from src.infrastructure.google_auth import GoogleAuthService
    if not GoogleAuthService.has_pending_auth():
        await message.answer("⚠️ Нет активного запроса. Сначала выполни /auth")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("❌ Код не указан.")
        return
    auth_code = parts[1].strip()
    status_msg = await message.answer("⏳ Проверяю код...")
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
    from src.infrastructure.google_auth import GoogleAuthService
    if GoogleAuthService.needs_authorization():
        pending = " (ожидается код)" if GoogleAuthService.has_pending_auth() else ""
        await message.answer(f"🔴 <b>Не авторизован</b>{pending}")
    else:
        await message.answer("🟢 <b>Авторизация активна</b>")

@dp.callback_query(F.data.startswith("plan_"))
async def handle_planning_callbacks(callback: CallbackQuery):
    action = callback.data.split("_")[1]  # 'approve' или 'cancel'
    
    # 1. Убираем клавиатуру у старого сообщения, чтобы не кликнули дважды
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    if action == "cancel":
        await callback.answer("Отменяю...")
        # Отправляем команду сброса агенту
        response = await agent.run("/reset_planning")
        await callback.message.answer(response)

    elif action == "approve":
        await callback.answer("Принято! Генерирую следующий этап...", show_alert=False)
        
        # Используем ProgressReporter для отображения статуса (как в handle_text)
        progress = ProgressReporter(callback.message.chat.id, bot)
        await progress.init_message("Анализирую утвержденный план...", "🤔")
        
        try:
            # 2. Отправляем агенту специальную фразу-триггер
            # StrategistAgent внутри run_conversation ждет именно "APPROVE_CURRENT_STAGE"
            response = await agent.run("APPROVE_CURRENT_STAGE", progress_callback=progress.send_status)
            
            # 3. Проверяем, нужна ли клавиатура для следующего этапа
            current_phase = await memory.get_planning_phase()
            
            # Кнопки показываем, если планирование продолжается (не IDLE)
            keyboard = None
            if current_phase != "IDLE":
                keyboard = get_planning_keyboard(show_approve=True)
            
            # 4. Выводим ответ
            await progress.finish_with_response(response, reply_markup=keyboard)
            
            # Фоновое сжатие истории (опционально)
            asyncio.create_task(agent.schedule_background_compression())
            
        except Exception as e:
            logger.error(f"Planning callback error: {e}")
            await progress.cleanup()
            await callback.message.answer(f"⚠️ Ошибка: {e}")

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
            await callback.answer("⚠️ Данные устарели", show_alert=True)
            await callback.message.edit_reply_markup(reply_markup=None)
            return

        await callback.answer("Записываю...")
        await log_nutrition_tool(data)
        
        original_text = callback.message.html_text or callback.message.text
        original_text = original_text.replace("📝 <b>Записать в журнал?</b>", "")
        final_text = f"{original_text}\n\n✅ <b>Записано в Google Fit</b>"
        
        try:
            await callback.message.edit_text(final_text, parse_mode="HTML", reply_markup=None)
        except:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer(f"✅ Записано: {data['food_item_name']}")

@dp.message(F.document)
async def handle_token_upload(message: types.Message):
    if message.document.file_name not in ["token.json", "credentials.json"]:
        await message.answer("⚠️ Принимаю только token.json или credentials.json")
        return
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, message.document.file_name)
    from src.infrastructure.google_auth import GoogleAuthService
    GoogleAuthService.invalidate_credentials()
    await message.answer(f"✅ Файл <b>{message.document.file_name}</b> сохранен.")

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    msg = await message.answer("📸 <i>Анализирую блюдо...</i>")
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    
    try:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_content = await bot.download_file(file.file_path)
        
        user_caption = message.caption or ""
        analysis_json = await nutritionist.analyze_food(file_content.read(), user_caption)
        analysis = json.loads(analysis_json)
        
        dish_name = analysis.get('dish_name', 'Неизвестное блюдо')
        calories = analysis.get('calories', 0)
        portion_grams = analysis.get('portion_grams', 0)
        today_summary = await fit_manager.get_today_nutrition_summary()
        
        nutrition_data = {
            "food_item_name": dish_name,
            "calories": calories,
            "protein": analysis.get('protein', 0),
            "fat": analysis.get('fat', 0),
            "carbs": analysis.get('carbs', 0),
            "meal_type": analysis.get('meal_type', 'unknown')
        }
        await memory.save_pending_nutrition(message.from_user.id, nutrition_data)
        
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

# --- ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ ДЛЯ РЕДАКТИРОВАНИЯ ---
async def _continue_in_same_message(message: types.Message, base_text: str, system_prompt: str):
    """
    Запускает агента и дописывает его ответ в текущее сообщение.
    Теперь поддерживает обработку [APPROVAL_REQUIRED] для цепочек действий.
    """
    try:
        # 1. Показываем статус "Думаю..." прямо в сообщении
        await message.edit_text(
            f"{base_text}\n\n⏳ <i>Агент анализирует...</i>",
            parse_mode="HTML",
            reply_markup=None
        )
        
        # 2. Запускаем агента
        response = await agent.run(system_prompt)
        
        # --- FIX: Обработка тегов подтверждения в цепочке действий ---
        match = re.search(r'\[APPROVAL_REQUIRED:(\d+)\]', response)
        keyboard = None
        
        if match:
            action_id = int(match.group(1))
            keyboard = get_confirmation_keyboard(action_id)
            # Убираем тег из текста
            response = response.replace(match.group(0), "").strip()
            response += "\n\n❓ <b>Требуется подтверждение:</b>"
        # -------------------------------------------------------------

        # 3. Финальное обновление сообщения
        final_text = f"{base_text}\n\n{response}"
        
        # Используем parse_mode=None если есть ошибки форматирования, 
        # но стараемся использовать HTML для красоты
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


# --- ОБНОВЛЕННЫЕ ХЕНДЛЕРЫ ПОДТВЕРЖДЕНИЯ ---

@dp.callback_query(F.data.startswith("confirm_act_"))
async def handle_action_confirm(callback: CallbackQuery):
    action_id = int(callback.data.split("_")[2])
    
    # 1. Получаем действие из БД
    action = await memory.get_pending_action(action_id)
    if not action:
        await callback.answer("⚠️ Действие устарело", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return

    # Убираем кнопки, ставим статус в "тоаст" уведомлении
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Принято, выполняю...", show_alert=False)
    
    try:
        # 2. Выполняем инструмент
        args = json.loads(action.tool_args_json)
        result_obj = await agent.tool_executor.execute(
            action.tool_name, 
            args, 
            bypass_safety=True
        )
        
        # 3. Удаляем черновик из БД
        await memory.delete_pending_action(action_id)
        
        # 4. ФОРМИРОВАНИЕ ОТВЕТА
        tool_output = result_obj.result
        
        # Если результат слишком длинный, берем первую строку (чтобы не забивать экран)
        # Агент всё равно получит полный результат в контекст
        if len(tool_output) > 200 and "\n" in tool_output:
             summary_line = tool_output.split("\n")[0]
             tool_output = f"{summary_line}..."

        # 🔥 FIX: РАДИКАЛЬНОЕ УПРОЩЕНИЕ
        # Вместо попыток найти и заменить текст черновика (что часто ломается из-за HTML),
        # мы просто СБРАСЫВАЕМ текст сообщения и ставим туда результат.
        # Черновик нам больше не нужен — действие уже выполнено.
        new_base_text = tool_output

        # 🔥 FIX: ЗАПРЕЩАЕМ ДУБЛИРОВАТЬ ГАЛОЧКИ
        system_injection = (
            f"SYSTEM_EVENT: User CONFIRMED action '{action.tool_name}'. "
            f"The following result is ALREADY displayed to the user: '{tool_output}'. "
            f"🛑 IMPORTANT: The user already sees the '✅ Success' message. "
            f"DO NOT start your response with '✅', 'Done', 'OK' or similar confirmations. "
            f"DO NOT repeat that the event was updated. "
            f"Start DIRECTLY with the next step, context, or question (e.g. 'Your schedule is now...')."
        )
        
        await _continue_in_same_message(callback.message, new_base_text, system_injection)
        
    except Exception as e:
        logger.error(f"Execution error: {e}")
        # При ошибке показываем старый текст + ошибку
        current_html = callback.message.html_text or callback.message.text
        await callback.message.edit_text(f"{current_html}\n\n❌ <b>Ошибка:</b> {e}")

@dp.callback_query(F.data.startswith("cancel_act_"))
async def handle_action_cancel(callback: CallbackQuery):
    action_id = int(callback.data.split("_")[2])
    
    action = await memory.get_pending_action(action_id)
    tool_name = action.tool_name if action else "unknown"
    preview_text = action.preview_text if action else ""
    
    await memory.delete_pending_action(action_id)
    await callback.answer("Отменено")
    
    # Получаем текст
    current_html = callback.message.html_text or callback.message.text
    current_html = re.sub(r'\[APPROVAL_REQUIRED:\d+\]', '', current_html)
    current_html = current_html.replace("\n\n❓ <b>Требуется подтверждение:</b>", "")
    
    # Заменяем черновик на статус отмены
    cancel_message = f"❌ Действие {tool_name} отменено."
    
    if preview_text and preview_text in current_html:
        new_base_text = current_html.replace(preview_text, cancel_message)
    else:
        new_base_text = f"{current_html}\n\n{cancel_message}"
        
    system_injection = (
        f"SYSTEM_EVENT: User CANCELLED action '{tool_name}'. "
        f"Ask user what to do next."
    )
    
    await _continue_in_same_message(callback.message, new_base_text, system_injection)

@dp.message(F.text)
async def handle_text(message: types.Message):
    typing_task = asyncio.create_task(_keep_typing(message.chat.id))
    progress = ProgressReporter(message.chat.id, bot)

    try:
        await progress.init_message("Обрабатываю запрос...", "🔄")
        response = await agent.run(message.text, progress_callback=progress.send_status)

        # --- HUMAN-IN-THE-LOOP CHECK ---
        # Ищем тег [APPROVAL_REQUIRED:123]
        match = re.search(r'\[APPROVAL_REQUIRED:(\d+)\]', response)

        keyboard = None
        if match:
            action_id = int(match.group(1))
            keyboard = get_confirmation_keyboard(action_id)
            # Убираем тег из текста, чтобы пользователь его не видел
            response = response.replace(match.group(0), "").strip()
            response += "\n\n❓ <b>Требуется подтверждение:</b>"

        elif await memory.get_planning_phase() != "IDLE":
            current_phase = await memory.get_planning_phase()
            show_approve = (current_phase != "PHASE_0_INTERVIEW")
            keyboard = get_planning_keyboard(show_approve=show_approve)

        edited = await progress.finish_with_response(response, reply_markup=keyboard)
        if not edited:
            try:
                await message.answer(response, reply_markup=keyboard)
            except TelegramBadRequest:
                plain_text = LifeOSAgent.strip_html(response)
                await message.answer(plain_text, parse_mode=None, reply_markup=keyboard)

        asyncio.create_task(agent.schedule_background_compression())

    except Exception as e:
        logger.error(f"Text error: {e}")
        await progress.cleanup()
        await message.answer(f"⚠️ Ошибка: {e}", parse_mode=None)
    finally:
        typing_task.cancel()

# --- SHUTDOWN HOOK ---
async def on_shutdown():
    """
    Корректное завершение работы при получении сигнала остановки.
    """
    logger.info("🛑 Остановка системы...")
    if scheduler.running:
        scheduler.shutdown(wait=False)
    
    # Закрываем клиенты агентов
    if hasattr(agent, 'client'):
        await agent.client.close()
    
    logger.info("✅ Services stopped.")

async def main():
    init_notification_system(scheduler, bot, ALLOWED_USER_ID)
    
    # 1. Получаем время вечернего ревью из базы (или дефолт 22:30)
    # Используем memory из глобальной области или контейнера
    review_time_str = await memory.get_preference("evening_review_time", "22:30")
    try:
        r_time = pendulum.parse(review_time_str)
        r_hour, r_minute = r_time.hour, r_time.minute
    except:
        r_hour, r_minute = 22, 30
        logger.warning(f"Invalid review time in DB: {review_time_str}, using default 22:30")

    # Планировщик
    scheduler.add_job(
        evening_daily_review, 
        CronTrigger(hour=r_hour, minute=r_minute), 
        id="daily_review", 
        replace_existing=True
    )
    logger.info(f"📅 Вечерний бриф запланирован на {r_hour:02d}:{r_minute:02d}")

    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=22, minute=0), id="weekly_review", replace_existing=True)
    scheduler.add_job(plan_morning_motivation, CronTrigger(hour=4, minute=0), id="planner_morning", replace_existing=True)
    
    scheduler.start()
    logger.info("LifeOS Bio-Bot запущен...")
    
    await bot.delete_webhook(drop_pending_updates=True)
    
    # Регистрируем хук (без закрытия сессии бота внутри!)
    dp.shutdown.register(on_shutdown)
    
    try:
        # aiogram сам вызовет on_shutdown при Ctrl+C, но вернет управление сюда
        await dp.start_polling(bot)
    except Exception as e:
        logger.error(f"Polling error: {e}")
    finally:
        # Закрываем сессию бота ТОЛЬКО ПОСЛЕ выхода из цикла поллинга
        logger.info("Closing bot session...")
        await bot.session.close()
        logger.info("Bot session closed.")

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен вручную.")
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")