"""
Инструменты для проактивных напоминаний.
Агент может самостоятельно ставить напоминания пользователю.

ВАЖНО: Напоминания сохраняются в SQLite и переживают перезапуск бота.
"""

import os
import pendulum
from datetime import datetime
from typing import Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.telemetry import logger

# Глобальные ссылки (инициализируются из main.py)
_scheduler: Optional[AsyncIOScheduler] = None
_bot = None
_user_id: Optional[str] = None
_user_tz: str = os.getenv("USER_TIMEZONE", "Europe/Berlin")


def init_notification_system(scheduler: AsyncIOScheduler, bot, user_id: str):
    """
    Инициализация системы уведомлений.
    Вызывается из main.py после создания scheduler и bot.
    """
    global _scheduler, _bot, _user_id
    _scheduler = scheduler
    _bot = bot
    _user_id = user_id
    
    # Логируем восстановленные напоминания из базы
    restored_jobs = [j for j in scheduler.get_jobs() if j.id.startswith("notification_")]
    if restored_jobs:
        logger.info(f"Восстановлено {len(restored_jobs)} напоминаний из базы")
        for job in restored_jobs:
            logger.debug(f"  - {job.id}: {job.next_run_time}")
    
    logger.info("Notification system initialized")


async def _send_scheduled_notification(message: str, job_id: str):
    """Сallback для отправки напоминания пользователю."""
    if not _bot or not _user_id:
        logger.error("Notification system not initialized!")
        return
    
    try:
        await _bot.send_message(
            chat_id=_user_id, 
            text=f"🔔 <b>Напоминание</b>\n\n{message}"
        )
        logger.info(f"Notification sent: {message[:50]}...")
    except Exception as e:
        logger.error(f"Failed to send notification: {e}")


async def schedule_notification_tool(args: dict) -> str:
    """
    Инструмент для планирования напоминания.
    
    Параметры:
    - message: Текст напоминания
    - time: Время в формате ISO (YYYY-MM-DDTHH:MM:SS) или относительное (+2h, +30m, +1d)
    """
    if not _scheduler:
        return "⚠️ Система уведомлений не инициализирована."
    
    message = args.get("message", "").strip()
    time_str = args.get("time", "").strip()
    
    if not message:
        return "⚠️ Нужно указать текст напоминания (message)."
    if not time_str:
        return "⚠️ Нужно указать время (time)."
    
    now = pendulum.now(tz=_user_tz)
    
    # Парсим время
    try:
        if time_str.startswith("+"):
            # Относительное время: +2h, +30m, +1d
            run_time = _parse_relative_time(now, time_str)
        else:
            # Абсолютное время ISO
            run_time = pendulum.parse(time_str, tz=_user_tz)
    except Exception as e:
        return f"⚠️ Неверный формат времени: {e}. Используй ISO (2026-01-11T14:30:00) или относительное (+2h, +30m)."
    
    # Проверяем, что время в будущем
    if run_time <= now:
        return "⚠️ Время напоминания должно быть в будущем."
    
    # Создаём уникальный ID для job
    job_id = f"notification_{now.timestamp()}_{hash(message) % 10000}"
    
    # Добавляем задачу в scheduler
    # ВАЖНО: передаём timezone-aware datetime, чтобы APScheduler правильно понял время
    _scheduler.add_job(
        _send_scheduled_notification,
        trigger=DateTrigger(run_date=run_time.in_tz(_user_tz)),
        args=[message, job_id],
        id=job_id,
        replace_existing=True
    )
    
    # Форматируем время для ответа
    formatted_time = run_time.format("D MMMM YYYY, HH:mm", locale="ru")
    delta = run_time.diff(now)
    
    if delta.in_hours() >= 1:
        delta_str = f"через {delta.in_hours()} ч"
    else:
        delta_str = f"через {delta.in_minutes()} мин"
    
    logger.info(f"Scheduled notification: '{message[:30]}...' at {run_time}")
    
    return f"✅ Напоминание запланировано на {formatted_time} ({delta_str}):\n\n📌 {message}"


def _parse_relative_time(now: pendulum.DateTime, time_str: str) -> pendulum.DateTime:
    """
    Парсит относительное время: +2h, +30m, +1d, +1h30m
    """
    time_str = time_str.lower().replace(" ", "")
    
    if not time_str.startswith("+"):
        raise ValueError("Relative time must start with +")
    
    time_str = time_str[1:]  # Убираем +
    
    hours = 0
    minutes = 0
    days = 0
    
    # Парсим дни
    if "d" in time_str:
        parts = time_str.split("d")
        days = int(parts[0])
        time_str = parts[1] if len(parts) > 1 else ""
    
    # Парсим часы
    if "h" in time_str:
        parts = time_str.split("h")
        hours = int(parts[0])
        time_str = parts[1] if len(parts) > 1 else ""
    
    # Парсим минуты
    if "m" in time_str:
        minutes = int(time_str.replace("m", ""))
    
    return now.add(days=days, hours=hours, minutes=minutes)


def list_scheduled_notifications_tool(args: dict) -> str:
    """
    Показать список запланированных напоминаний.
    """
    if not _scheduler:
        return "⚠️ Система уведомлений не инициализирована."
    
    jobs = [job for job in _scheduler.get_jobs() if job.id.startswith("notification_")]
    
    if not jobs:
        return "📭 Нет запланированных напоминаний."
    
    report = "🔔 <b>Запланированные напоминания:</b>\n\n"
    for job in sorted(jobs, key=lambda j: j.next_run_time):
        run_time = pendulum.instance(job.next_run_time)
        formatted_time = run_time.format("D MMM HH:mm", locale="ru")
        # Получаем текст из аргументов job
        message = job.args[0] if job.args else "?"
        report += f"⏰ {formatted_time}: {message[:50]}{'...' if len(message) > 50 else ''}\n"
        report += f"   <i>ID: {job.id}</i>\n"
    
    return report


def cancel_notification_tool(args: dict) -> str:
    """
    Отменить запланированное напоминание по ID.
    """
    if not _scheduler:
        return "⚠️ Система уведомлений не инициализирована."
    
    job_id = args.get("job_id", "").strip()
    
    if not job_id:
        return "⚠️ Нужно указать ID напоминания (job_id). Используй list_notifications, чтобы увидеть ID."
    
    try:
        _scheduler.remove_job(job_id)
        return f"✅ Напоминание отменено (ID: {job_id})"
    except Exception as e:
        return f"⚠️ Не удалось отменить: {e}"
