import os
import sys
import asyncio
import pendulum
import signal
from dotenv import load_dotenv
from datetime import datetime, timedelta

load_dotenv(override=True)

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties 
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

from src.infrastructure.container import init_container, ServiceContainer
from src.infrastructure.middlewares import AccessControlMiddleware, LoggingMiddleware
from src.database.memory import AgentMemory
from src.infrastructure.vector_store import build_vector_store
from src.agents.core_agent import LifeOSAgent
from src.agents.strategist import StrategistAgent
from src.agents.health_coach import HealthCoachAgent
from src.services.auth_service import AuthService
from src.services.embedding_service import OpenAIEmbeddingService
from src.services.voice_service import VoiceService
from src.tools.notification_tools import init_notification_system
from src.database.repositories import GoogleIntegrationRepository
from src.infrastructure.google_auth import GoogleAuthService

# Import handlers and jobs
from src.handlers import commands, callbacks, media, messages, planning_callbacks, action_callbacks
from src.jobs import evening_daily_review, weekly_review_job, monthly_review_job, plan_morning_motivation, weekly_burnout_check_job
from src.utils.logger import logger, setup_logging

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = str(os.getenv("ALLOWED_USER_ID"))
USER_TZ = os.getenv("USER_TIMEZONE", "UTC")

async def on_shutdown(container: "ServiceContainer", scheduler: AsyncIOScheduler, bot: Bot):
    """Graceful shutdown."""
    logger.info("🛑 Stopping system...")

    if scheduler.running:
        scheduler.shutdown(wait=True)

    if container.core_agent and hasattr(container.core_agent, "client"):
        await container.core_agent.client.close()

    if container.has_memory():
        await container.memory.close()

    await bot.session.close()

    logger.info("✅ Services stopped.")

async def main():
    # 1. Infrastructure initialization
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    
    # Middleware
    dp.message.middleware(LoggingMiddleware())
    dp.callback_query.middleware(LoggingMiddleware())
    dp.message.middleware(AccessControlMiddleware())
    dp.callback_query.middleware(AccessControlMiddleware())
    
    # Scheduler
    jobs_db = os.getenv("JOBS_DB_URL", "sqlite:///data/lifeos_jobs.sqlite")
    jobstores = {
        'default': SQLAlchemyJobStore(url=jobs_db)
    }
    scheduler = AsyncIOScheduler(timezone=USER_TZ, jobstores=jobstores)
    
    # 2. Dependency Injection Container
    container = init_container()
    
    # Agent (important: create BEFORE Memory to reuse OpenAI client)
    agent = LifeOSAgent(container=container)

    embedding_service = OpenAIEmbeddingService(client=agent.client)
    db_path = os.getenv("DB_PATH", "data/lifeos.db")
    memory = AgentMemory(
        db_path=db_path, 
        vector_store_factory=build_vector_store, 
        embedding_service=embedding_service
    )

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
        energy_state_repo=memory.energy_state_repo,
        token_service=memory.token_service,
    )
    container.register_user(ALLOWED_USER_ID, USER_TZ)

    # Configure Google Auth BEFORE creating agents that use GoogleFitManager internally
    google_repo = GoogleIntegrationRepository(memory._session_maker)
    GoogleAuthService.configure(repo=google_repo, user_id=ALLOWED_USER_ID)

    strategist = StrategistAgent()
    health_coach = HealthCoachAgent()

    container.register_strategist(strategist)
    container.register_health_coach(health_coach)

    auth_service = AuthService()
    container.register_auth_service(auth_service)

    voice_service = VoiceService(client=agent.client)
    container.register_voice_service(voice_service)
    
    # Agent (important: register AFTER container setup because it depends on it)
    container.register_core_agent(agent)
    
    # Initialize notification system
    init_notification_system(scheduler, bot, ALLOWED_USER_ID)
    
    # 3. Router (handler) registration
    dp.include_router(commands.router)
    dp.include_router(callbacks.router)
    dp.include_router(planning_callbacks.router)
    dp.include_router(action_callbacks.router)
    dp.include_router(media.router)
    dp.include_router(messages.router) # Must be last; catches all text messages
    
    # 4. Job scheduling
    review_time_str = await container.profile_repo.get_preference("evening_review_time", "22:30")
    try:
        r_time = pendulum.parse(review_time_str)
        r_hour, r_minute = r_time.hour, r_time.minute
    except:
        r_hour, r_minute = 22, 30
        logger.warning(f"Invalid review time in DB: {review_time_str}, using default 22:30")

    scheduler.add_job(
        evening_daily_review, 
        CronTrigger(hour=r_hour, minute=r_minute, timezone=container.user_tz), 
        id="daily_review", 
        replace_existing=True
    )
    logger.info(f"📅 Evening brief scheduled at {r_hour:02d}:{r_minute:02d}")

    scheduler.add_job(weekly_review_job, CronTrigger(day_of_week='sun', hour=22, minute=0, timezone=container.user_tz), id="weekly_review", replace_existing=True)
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
    scheduler.add_job(plan_morning_motivation, CronTrigger(hour=4, minute=0, timezone=container.user_tz), id="planner_morning", replace_existing=True)
    scheduler.add_job(
        weekly_burnout_check_job,
        CronTrigger(day_of_week='sun', hour=19, minute=0, timezone=container.user_tz),
        id="weekly_burnout_check",
        replace_existing=True,
    )
    
    scheduler.start()
    logger.info("📅 Job scheduler started (Monthly Review: day 1, 09:00)")
    logger.info("LifeOS Bio-Bot started...")
    
    await bot.delete_webhook(drop_pending_updates=True)

    stop_event = asyncio.Event()

    def _on_signal(signum, frame):
        logger.debug("🛑 Shutdown signal received...")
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

    from alembic.config import Config
    from alembic import command as alembic_command
    alembic_command.upgrade(Config("alembic.ini"), "head")

    setup_logging()

    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped manually.")
    except Exception as e:
        logger.exception(f"Critical error: {e}")