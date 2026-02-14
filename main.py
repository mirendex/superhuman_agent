import os
import sys
import asyncio
import logging
import pendulum
import signal
from dotenv import load_dotenv
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties 
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

from src.infrastructure.container import init_container, ServiceContainer
from src.infrastructure.middlewares import AccessControlMiddleware
from src.database.memory import AgentMemory
from src.infrastructure.vector_store import build_vector_store
from src.agents.core_agent import LifeOSAgent
from src.agents.strategist import StrategistAgent
from src.agents.health_coach import HealthCoachAgent
from src.services.auth_service import AuthService
from src.services.embedding_service import OpenAIEmbeddingService
from src.tools.notification_tools import init_notification_system

# Импорт хендлеров и задач
from src.handlers import commands, callbacks, media, messages, planning_callbacks, action_callbacks
from src.jobs import evening_daily_review, weekly_review_job, monthly_review_job, plan_morning_motivation

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = str(os.getenv("ALLOWED_USER_ID"))
USER_TZ = os.getenv("USER_TIMEZONE", "Europe/Berlin")

async def on_shutdown(container: "ServiceContainer", scheduler: AsyncIOScheduler, bot: Bot):
    """Корректное завершение работы."""
    logger.info("🛑 Остановка системы...")

    if scheduler.running:
        scheduler.shutdown(wait=True)

    if container.core_agent and hasattr(container.core_agent, "client"):
        await container.core_agent.client.close()

    if container.has_memory():
        await container.memory.close()

    await bot.session.close()

    logger.info("✅ Services stopped.")

async def main():
    # 1. Инициализация инфраструктуры
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    
    # Middleware
    dp.message.middleware(AccessControlMiddleware())
    dp.callback_query.middleware(AccessControlMiddleware())
    
    # Планировщик
    jobstores = {
        'default': SQLAlchemyJobStore(url='sqlite:///lifeos_jobs.sqlite')
    }
    scheduler = AsyncIOScheduler(timezone=USER_TZ, jobstores=jobstores)
    
    # 2. Dependency Injection Container
    container = init_container()
    
    # Агент (важно: создаём ДО Memory, чтобы переиспользовать OpenAI клиент)
    agent = LifeOSAgent(container=container)

    embedding_service = OpenAIEmbeddingService(client=agent.client)
    memory = AgentMemory(vector_store_factory=build_vector_store, embedding_service=embedding_service)
    strategist = StrategistAgent()
    health_coach = HealthCoachAgent()
    
    container.register_bot(bot)
    container.register_scheduler(scheduler)
    container.register_memory(memory)
    await memory.ensure_initialized()
    container.register_repositories(
        messages_repo=memory.messages_repo,
        profile_repo=memory.profile_repo,
        nutrition_repo=memory.nutrition_repo,
        facts_repo=memory.facts_repo,
        system_state_repo=memory.system_state_repo,
        pending_actions_repo=memory.pending_actions_repo,
        goals_repo=memory.goals_repo,
        reviews_repo=memory.reviews_repo,
        checkins_repo=memory.checkins_repo,
        token_service=memory.token_service,
    )
    container.register_strategist(strategist)
    container.register_health_coach(health_coach)
    container.register_user(ALLOWED_USER_ID, USER_TZ)

    auth_service = AuthService()
    container.register_auth_service(auth_service)
    
    # Агент (важно: регистрируем ПОСЛЕ создания контейнера, так как он его использует)
    container.register_core_agent(agent)
    
    # Инициализация системы уведомлений
    init_notification_system(scheduler, bot, ALLOWED_USER_ID)
    
    # 3. Регистрация роутеров (хендлеров)
    dp.include_router(commands.router)
    dp.include_router(callbacks.router)
    dp.include_router(planning_callbacks.router)
    dp.include_router(action_callbacks.router)
    dp.include_router(media.router)
    dp.include_router(messages.router) # Должен быть последним, т.к. ловит весь текст
    
    # 4. Планирование задач
    review_time_str = await container.profile_repo.get_preference("evening_review_time", "22:30")
    try:
        r_time = pendulum.parse(review_time_str)
        r_hour, r_minute = r_time.hour, r_time.minute
    except:
        r_hour, r_minute = 22, 30
        logger.warning(f"Invalid review time in DB: {review_time_str}, using default 22:30")

    scheduler.add_job(
        evening_daily_review, 
        CronTrigger(hour=r_hour, minute=r_minute), 
        id="daily_review", 
        replace_existing=True
    )
    logger.info(f"📅 Вечерний бриф запланирован на {r_hour:02d}:{r_minute:02d}")

    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=22, minute=0), id="weekly_review", replace_existing=True)
    scheduler.add_job(
        monthly_review_job,
        trigger="cron",
        day=1,
        hour=10,
        minute=0,
        id="monthly_review",
        replace_existing=True,
        timezone=container.user_tz
    )
    scheduler.add_job(plan_morning_motivation, CronTrigger(hour=4, minute=0), id="planner_morning", replace_existing=True)
    
    scheduler.start()
    logger.info("📅 Планировщик задач запущен (Monthly Review: 1-е число, 09:00)")
    logger.info("LifeOS Bio-Bot запущен...")
    
    await bot.delete_webhook(drop_pending_updates=True)

    stop_event = asyncio.Event()

    def _on_signal(signum, frame):
        logger.debug("🛑 Получен сигнал остановки...")
        if not stop_event.is_set():
            stop_event.set()
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon_threadsafe(lambda: asyncio.create_task(dp.stop_polling()))
        except RuntimeError:
            pass

    try:
        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)
    except Exception:
        pass

    async def _on_shutdown():
        await on_shutdown(container, scheduler, bot)

    dp.shutdown.register(_on_shutdown)
    
    try:
        await dp.start_polling(bot, stop_event=stop_event, handle_signals=False)
    except Exception as e:
        logger.error(f"Polling error: {e}")
    finally:
        try:
            await bot.session.close()
        except Exception:
            pass
        logger.debug("Bot session closed.")

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен вручную.")
    except Exception as e:
        logger.exception(f"Критическая ошибка: {e}")