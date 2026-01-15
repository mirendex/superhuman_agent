"""
Инструменты для проактивных напоминаний.
Агент может самостоятельно ставить напоминания пользователю.

ВАЖНО: Напоминания сохраняются в SQLite и переживают перезапуск бота.

Архитектура:
- NotificationService: класс с Dependency Injection для scheduler, bot, user_id
- get_notification_service(): Service Locator для получения инициализированного сервиса
- Обёртки-функции для обратной совместимости с существующим кодом
- _send_notification_job(): Глобальная функция-callback для APScheduler (сериализуемая)
"""

import os
import asyncio
import pendulum
from datetime import datetime
from typing import Optional, TYPE_CHECKING
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.telemetry import logger

if TYPE_CHECKING:
    from aiogram import Bot


# --- Глобальные переменные для сериализуемого callback ---
# APScheduler с SQLAlchemy JobStore требует сериализуемые функции
_global_bot: Optional["Bot"] = None
_global_user_id: Optional[str] = None


async def _send_notification_job(message: str, job_id: str):
    """
    Глобальная функция для отправки напоминания.
    Используется APScheduler, который не может сериализовать методы класса.
    """
    global _global_bot, _global_user_id
    
    if not _global_bot or not _global_user_id:
        logger.error(f"Notification callback: bot or user_id not set! job_id={job_id}")
        return
    
    try:
        await _global_bot.send_message(
            chat_id=_global_user_id, 
            text=f"🔔 <b>Напоминание</b>\n\n{message}"
        )
        logger.info(f"Notification sent: {message[:50]}...")
    except Exception as e:
        logger.error(f"Failed to send notification: {e}")


class NotificationService:
    """
    Сервис уведомлений с Dependency Injection.
    Все зависимости передаются через конструктор.
    """
    
    def __init__(
        self, 
        scheduler: AsyncIOScheduler, 
        bot: "Bot", 
        user_id: str,
        user_tz: str = None
    ):
        global _global_bot, _global_user_id
        
        self._scheduler = scheduler
        self._bot = bot
        self._user_id = user_id
        self._user_tz = user_tz or os.getenv("USER_TIMEZONE", "Europe/Berlin")
        
        # Устанавливаем глобальные переменные для callback
        _global_bot = bot
        _global_user_id = user_id
        
        # Логируем восстановленные напоминания из базы
        restored_jobs = [j for j in scheduler.get_jobs() if j.id.startswith("notification_")]
        if restored_jobs:
            logger.info(f"Восстановлено {len(restored_jobs)} напоминаний из базы")
            for job in restored_jobs:
                logger.debug(f"  - {job.id}: {job.next_run_time}")
        
        logger.info("NotificationService initialized")
    
    @property
    def scheduler(self) -> AsyncIOScheduler:
        return self._scheduler
    
    @property
    def bot(self) -> "Bot":
        return self._bot
    
    @property
    def user_id(self) -> str:
        return self._user_id
    
    @property
    def user_tz(self) -> str:
        return self._user_tz

    async def schedule_notification(self, message: str, time_str: str) -> str:
        """
        Планирует напоминание.
        
        Параметры:
        - message: Текст напоминания
        - time_str: Время в формате ISO (YYYY-MM-DDTHH:MM:SS) или относительное (+2h, +30m, +1d)
        """
        message = message.strip()
        time_str = time_str.strip()
        
        if not message:
            return "⚠️ Нужно указать текст напоминания (message)."
        if not time_str:
            return "⚠️ Нужно указать время (time)."
        
        now = pendulum.now(tz=self._user_tz)
        
        # Парсим время
        try:
            if time_str.startswith("+"):
                run_time = _parse_relative_time(now, time_str)
            else:
                run_time = pendulum.parse(time_str, tz=self._user_tz)
        except Exception as e:
            return f"⚠️ Неверный формат времени: {e}. Используй ISO (2026-01-11T14:30:00) или относительное (+2h, +30m)."
        
        if run_time <= now:
            return "⚠️ Время напоминания должно быть в будущем."
        
        job_id = f"notification_{now.timestamp()}_{hash(message) % 10000}"
        
        # Используем глобальную функцию _send_notification_job вместо метода класса
        # Это необходимо для сериализации в SQLAlchemy JobStore
        self._scheduler.add_job(
            _send_notification_job,
            trigger=DateTrigger(run_date=run_time.in_tz(self._user_tz)),
            args=[message, job_id],
            id=job_id,
            replace_existing=True
        )
        
        formatted_time = run_time.format("D MMMM YYYY, HH:mm", locale="ru")
        delta = run_time.diff(now)
        
        if delta.in_hours() >= 1:
            delta_str = f"через {delta.in_hours()} ч"
        else:
            delta_str = f"через {delta.in_minutes()} мин"
        
        logger.info(f"Scheduled notification: '{message[:30]}...' at {run_time}")
        
        return f"✅ Напоминание запланировано на {formatted_time} ({delta_str}):\n\n📌 {message}"

    def list_scheduled_notifications(self) -> str:
        """Показать список запланированных напоминаний."""
        jobs = [job for job in self._scheduler.get_jobs() if job.id.startswith("notification_")]
        
        if not jobs:
            return "📭 Нет запланированных напоминаний."
        
        report = "🔔 <b>Запланированные напоминания:</b>\n\n"
        for job in sorted(jobs, key=lambda j: j.next_run_time):
            run_time = pendulum.instance(job.next_run_time)
            formatted_time = run_time.format("D MMM HH:mm", locale="ru")
            message = job.args[0] if job.args else "?"
            report += f"⏰ {formatted_time}: {message[:50]}{'...' if len(message) > 50 else ''}\n"
            report += f"   <i>ID: {job.id}</i>\n"
        
        return report

    def cancel_notification(self, job_id: str) -> str:
        """Отменить запланированное напоминание по ID."""
        job_id = job_id.strip()
        
        if not job_id:
            return "⚠️ Нужно указать ID напоминания (job_id). Используй list_notifications, чтобы увидеть ID."
        
        try:
            self._scheduler.remove_job(job_id)
            return f"✅ Напоминание отменено (ID: {job_id})"
        except Exception as e:
            return f"⚠️ Не удалось отменить: {e}"


# --- Service Locator Pattern ---
_notification_service: Optional[NotificationService] = None


def init_notification_system(scheduler: AsyncIOScheduler, bot: "Bot", user_id: str):
    """
    Инициализация системы уведомлений (для обратной совместимости).
    Создаёт singleton экземпляр NotificationService.
    """
    global _notification_service
    _notification_service = NotificationService(scheduler, bot, user_id)


def get_notification_service() -> Optional[NotificationService]:
    """
    Получить инициализированный сервис уведомлений.
    Возвращает None, если сервис не был инициализирован.
    """
    return _notification_service


# --- Вспомогательная функция парсинга времени ---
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


# --- Функции-обёртки для обратной совместимости ---
# Эти функции делегируют вызовы к NotificationService

async def schedule_notification_tool(args: dict) -> str:
    """
    Инструмент для планирования напоминания (обёртка для обратной совместимости).
    
    Параметры:
    - message: Текст напоминания
    - time: Время в формате ISO (YYYY-MM-DDTHH:MM:SS) или относительное (+2h, +30m, +1d)
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Система уведомлений не инициализирована."
    
    message = args.get("message", "")
    time_str = args.get("time", "")
    return await service.schedule_notification(message, time_str)


def list_scheduled_notifications_tool(args: dict) -> str:
    """
    Показать список запланированных напоминаний (обёртка для обратной совместимости).
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Система уведомлений не инициализирована."
    
    return service.list_scheduled_notifications()


def cancel_notification_tool(args: dict) -> str:
    """
    Отменить запланированное напоминание по ID (обёртка для обратной совместимости).
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Система уведомлений не инициализирована."
    
    job_id = args.get("job_id", "")
    return service.cancel_notification(job_id)
