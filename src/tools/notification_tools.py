"""
Инструменты для проактивных напоминаний.
Агент может самостоятельно ставить напоминания пользователю.

ВАЖНО: Напоминания сохраняются в SQLite и переживают перезапуск бота.

Архитектура:
- NotificationService: класс с Dependency Injection для scheduler, bot, user_id
- ServiceContainer: централизованное хранилище зависимостей
- _send_notification_job(): Глобальная функция-callback для APScheduler (сериализуемая)
"""

import os
import asyncio
import pendulum
import re
import json
from datetime import datetime
from typing import Optional, TYPE_CHECKING
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.telemetry import logger
from src.infrastructure.container import get_container
from src.keyboards import get_confirmation_keyboard
from src.utils.formatting import safe_send_message

if TYPE_CHECKING:
    from aiogram import Bot


async def _send_notification_job(message: str, job_id: str):
    """
    Глобальная функция для отправки напоминания.
    Используется APScheduler, который не может сериализовать методы класса.
    Получает bot и user_id из ServiceContainer.
    """
    try:
        container = get_container()
        bot = container.bot
        user_id = container.user_id
    except RuntimeError as e:
        logger.error(f"Notification callback: container not ready! job_id={job_id}, error={e}")
        return
    
    try:
        await bot.send_message(
            chat_id=user_id, 
            text=f"🔔 <b>Напоминание</b>\n\n{message}"
        )
        logger.info(f"Notification sent: {message[:50]}...")
    except Exception as e:
        logger.error(f"Failed to send notification: {e}")


def _extract_approval(text: str):
    """Возвращает (text_without_tag, approval_ids, batch_id) при наличии тега подтверждения."""
    match = re.search(r'\[APPROVAL_REQUIRED:([\d,]+)(?:;BATCH:([A-Za-z0-9_-]+))?\]', text)
    if not match:
        return text, [], None

    action_ids = []
    for raw_id in match.group(1).split(","):
        raw_id = raw_id.strip()
        if not raw_id:
            continue
        try:
            action_ids.append(int(raw_id))
        except ValueError:
            continue

    clean_text = text.replace(match.group(0), "").strip()
    return clean_text, action_ids, match.group(2)


async def _agent_wakeup_job(context: str, job_id: str):
    """
    Колбэк, который БУДИТ агента.
    Вместо отправки текста, он запускает мыслительный процесс агента.
    """
    try:
        container = get_container()
        agent = container.core_agent
        user_id = container.user_id
        bot = container.bot
        
        # 1. Показываем юзеру, что агент "печатает" (проснулся)
        await bot.send_chat_action(chat_id=user_id, action="typing")
        
        # 2. Формируем "Промпт из прошлого"
        # SYSTEM_WAKEUP - это триггер, который агент не показывает юзеру, но обрабатывает
        wakeup_prompt = f"SYSTEM_WAKEUP: {context}"
        
        # 3. Запускаем агента
        # Он сгенерирует ответ и сам отправит его пользователю через стандартный механизм
        response = await agent.run(wakeup_prompt)
        
        # 4. Отправляем ответ (если agent.run сам не отправляет, зависит от реализации)
        # В вашей архитектуре agent.run возвращает строку, отправляем её:
        final_text, approval_ids, batch_id = _extract_approval(response)
        await safe_send_message(bot, user_id, final_text)

        if approval_ids:
            pending_actions_repo = container.pending_actions_repo
            system_state_repo = container.system_state_repo
            first_id = approval_ids[0]
            remaining_ids = approval_ids[1:]
            action = await pending_actions_repo.get_action(first_id)
            preview = action.preview_text if action else "Черновик создан."
            approval_text = f"{preview}\n\n❓ <b>Требуется подтверждение:</b>"
            await safe_send_message(
                bot,
                user_id,
                approval_text,
                reply_markup=get_confirmation_keyboard(first_id),
            )

            if batch_id and remaining_ids:
                await system_state_repo.set_state(
                    f"approval_queue:{batch_id}",
                    json.dumps(remaining_ids, ensure_ascii=False),
                )
        
        logger.info(f"⏰ Agent woke up for: {context}")
        
    except Exception as e:
        logger.error(f"Failed to wake up agent: {e}")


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
        self._scheduler = scheduler
        self._bot = bot
        self._user_id = user_id
        self._user_tz = user_tz or os.getenv("USER_TIMEZONE", "Europe/Berlin")
        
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
            return f"⚠️ Неверный формат времени: {e}. Используй ISO (2026-01-11T14:30:00) или относительное (+2h, +30m, +1d)."
        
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

    async def schedule_agent_wakeup(self, context: str, time_str: str) -> str:
        """
        Планирует пробуждение самого агента.
        context: То, что агент должен 'вспомнить' при пробуждении.
        """
        context = context.strip()
        time_str = time_str.strip()
        
        if not context:
            return "⚠️ Нужно указать контекст для пробуждения (context)."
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
            return f"⚠️ Неверный формат времени: {e}. Используй ISO (2026-01-11T14:30:00) или относительное (+2h, +30m, +1d)."
        
        if run_time <= now:
            return "⚠️ Время напоминания должно быть в будущем."
        
        job_id = f"wakeup_{now.timestamp()}_{hash(context) % 10000}"
        
        # Используем глобальную функцию _agent_wakeup_job вместо метода класса
        # Это необходимо для сериализации в SQLAlchemy JobStore
        self._scheduler.add_job(
            _agent_wakeup_job,
            trigger=DateTrigger(run_date=run_time.in_tz(self._user_tz)),
            args=[context, job_id],
            id=job_id,
            replace_existing=True
        )
        
        formatted_time = run_time.format("D MMMM YYYY, HH:mm", locale="ru")
        delta = run_time.diff(now)
        
        if delta.in_hours() >= 1:
            delta_str = f"через {delta.in_hours()} ч"
        else:
            delta_str = f"через {delta.in_minutes()} мин"
        
        logger.info(f"Scheduled agent wakeup: '{context[:30]}...' at {run_time}")
        
        return f"⏰ Я поставил себе внутренний будильник на {formatted_time} ({delta_str}):\n\n📌 {context}"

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


# --- Service Locator через Container ---

def init_notification_system(scheduler: AsyncIOScheduler, bot: "Bot", user_id: str):
    """
    Инициализация системы уведомлений.
    Создаёт NotificationService и регистрирует его в контейнере.
    """
    service = NotificationService(scheduler, bot, user_id)
    get_container().register_notification_service(service)


def get_notification_service() -> Optional[NotificationService]:
    """
    Получить инициализированный сервис уведомлений.
    Возвращает None, если сервис не был инициализирован.
    """
    try:
        return get_container().notification_service
    except RuntimeError:
        return None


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
    Инструмент для планирования ПРОСТОГО напоминания пользователю
    (обёртка для обратной совместимости).

    ВАЖНО:
    - Используется для односторонних reminders: вода, лекарства, таймер, встреча.
    - НЕ используется для интерактивного follow-up от агента (для этого schedule_checkin_tool).
    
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


async def schedule_checkin_tool(args: dict) -> str:
    """
    Инструмент для планирования чек-ина агента.

        ВАЖНО:
        - Используется только когда агент должен сам вернуться в диалог
            и спросить результат/сделать follow-up.
        - НЕ замена обычному пользовательскому reminder (для него schedule_notification_tool).
    
    Параметры:
    - context: Контекст для пробуждения (напоминание агенту)
    - time: Время в формате ISO (YYYY-MM-DDTHH:MM:SS) или относительное (+2h, +30m, +1d)
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Система уведомлений не инициализирована."
    
    context = args.get("context", "")
    time_str = args.get("time", "")
    return await service.schedule_agent_wakeup(context, time_str)
