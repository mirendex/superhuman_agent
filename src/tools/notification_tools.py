"""
Tools for proactive reminders.
The agent can schedule reminders for the user autonomously.

IMPORTANT: Reminders are persisted in SQLite and survive bot restarts.

Architecture:
- NotificationService: DI-based class for scheduler, bot, user_id
- ServiceContainer: centralized dependency storage
- _send_notification_job(): global APScheduler callback (serializable)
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
    Global function that sends a reminder.
    Used by APScheduler, which cannot serialize class methods.
    Retrieves bot and user_id from ServiceContainer.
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
            text=f"🔔 <b>Reminder</b>\n\n{message}"
        )
        logger.info(f"Notification sent: {message[:50]}...")
    except Exception as e:
        logger.error(f"Failed to send notification: {e}")


def _extract_approval(text: str):
    """Return (text_without_tag, approval_ids, batch_id) when approval tag is present."""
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
    Callback that wakes the agent up.
    Instead of sending static text, it triggers agent reasoning.
    """
    try:
        container = get_container()
        agent = container.core_agent
        user_id = container.user_id
        bot = container.bot
        
        # 1. Show typing status so user sees the agent woke up
        await bot.send_chat_action(chat_id=user_id, action="typing")
        
        # 2. Build a wake-up prompt
        # SYSTEM_WAKEUP is an internal trigger processed by the agent
        wakeup_prompt = f"SYSTEM_WAKEUP: {context}"
        
        # 3. Run the agent
        response = await agent.run(wakeup_prompt)
        
        # 4. Send response text (agent.run returns text in this architecture)
        final_text, approval_ids, batch_id = _extract_approval(response)
        await safe_send_message(bot, user_id, final_text)

        if approval_ids:
            pending_actions_repo = container.pending_actions_repo
            system_state_repo = container.system_state_repo
            first_id = approval_ids[0]
            remaining_ids = approval_ids[1:]
            action = await pending_actions_repo.get_action(first_id)
            preview = action.preview_text if action else "Draft created."
            approval_text = f"{preview}\n\n❓ <b>Confirmation required:</b>"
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
    Notification service with dependency injection.
    All dependencies are passed through constructor.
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
        
        # Log reminders restored from database
        restored_jobs = [j for j in scheduler.get_jobs() if j.id.startswith("notification_")]
        if restored_jobs:
            logger.info(f"Restored {len(restored_jobs)} reminders from database")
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
        Schedule a reminder.

        Params:
        - message: Reminder text
        - time_str: ISO time (YYYY-MM-DDTHH:MM:SS) or relative (+2h, +30m, +1d)
        """
        message = message.strip()
        time_str = time_str.strip()
        
        if not message:
            return "⚠️ Reminder text is required (message)."
        if not time_str:
            return "⚠️ Time is required (time)."
        
        now = pendulum.now(tz=self._user_tz)
        
        # Parse time
        try:
            if time_str.startswith("+"):
                run_time = _parse_relative_time(now, time_str)
            else:
                run_time = pendulum.parse(time_str, tz=self._user_tz)
        except Exception as e:
            return f"⚠️ Invalid time format: {e}. Use ISO (2026-01-11T14:30:00) or relative (+2h, +30m, +1d)."
        
        if run_time <= now:
            return "⚠️ Reminder time must be in the future."
        
        job_id = f"notification_{now.timestamp()}_{hash(message) % 10000}"
        
        # Use global function instead of class method (serialization-safe)
        self._scheduler.add_job(
            _send_notification_job,
            trigger=DateTrigger(run_date=run_time.in_tz(self._user_tz)),
            args=[message, job_id],
            id=job_id,
            replace_existing=True
        )
        
        formatted_time = run_time.format("D MMMM YYYY, HH:mm", locale="en")
        delta = run_time.diff(now)
        
        if delta.in_hours() >= 1:
            delta_str = f"in {delta.in_hours()} h"
        else:
            delta_str = f"in {delta.in_minutes()} min"
        
        logger.info(f"Scheduled notification: '{message[:30]}...' at {run_time}")

        existing_list = self.list_scheduled_notifications()
        prefix = existing_list + "\n\n" if "No scheduled" not in existing_list else ""
        return prefix + f"✅ Reminder scheduled for {formatted_time} ({delta_str}):\n\n📌 {message}"

    async def schedule_agent_wakeup(self, context: str, time_str: str) -> str:
        """
        Schedule agent wake-up.
        context: what the agent should recall when waking up.
        """
        context = context.strip()
        time_str = time_str.strip()
        
        if not context:
            return "⚠️ Wake-up context is required (context)."
        if not time_str:
            return "⚠️ Time is required (time)."
        
        now = pendulum.now(tz=self._user_tz)
        
        # Parse time
        try:
            if time_str.startswith("+"):
                run_time = _parse_relative_time(now, time_str)
            else:
                run_time = pendulum.parse(time_str, tz=self._user_tz)
        except Exception as e:
            return f"⚠️ Invalid time format: {e}. Use ISO (2026-01-11T14:30:00) or relative (+2h, +30m, +1d)."
        
        if run_time <= now:
            return "⚠️ Wake-up time must be in the future."

        # Duplicate time guard: prevent two wakeup check-ins within 5 minutes of each other
        existing_wakeups = [j for j in self._scheduler.get_jobs() if j.id.startswith("wakeup_")]
        CONFLICT_WINDOW_MINUTES = 5
        for job in existing_wakeups:
            if job.next_run_time is None:
                continue
            existing_run = pendulum.instance(job.next_run_time)
            diff_minutes = abs(existing_run.diff(run_time).in_minutes())
            if diff_minutes < CONFLICT_WINDOW_MINUTES:
                existing_formatted = existing_run.format("D MMMM YYYY, HH:mm", locale="en")
                existing_context = job.args[0][:60] if job.args else "?"
                return (
                    f"⚠️ A check-in is already scheduled at {existing_formatted} "
                    f"(within {CONFLICT_WINDOW_MINUTES} min window):\n"
                    f"📌 {existing_context}\n"
                    f"Cancel it first with <b>cancel_notification</b> (ID: {job.id}) if you want to replace it."
                )

        job_id = f"wakeup_{now.timestamp()}_{hash(context) % 10000}"
        
        # Use global function instead of class method (serialization-safe)
        self._scheduler.add_job(
            _agent_wakeup_job,
            trigger=DateTrigger(run_date=run_time.in_tz(self._user_tz)),
            args=[context, job_id],
            id=job_id,
            replace_existing=True
        )
        
        formatted_time = run_time.format("D MMMM YYYY, HH:mm", locale="en")
        delta = run_time.diff(now)
        
        if delta.in_hours() >= 1:
            delta_str = f"in {delta.in_hours()} h"
        else:
            delta_str = f"in {delta.in_minutes()} min"
        
        logger.info(f"Scheduled agent wakeup: '{context[:30]}...' at {run_time}")

        wakeup_jobs = [j for j in self._scheduler.get_jobs() if j.id.startswith("wakeup_")]
        if wakeup_jobs:
            wakeup_list = "⏰ <b>Existing self-wakeups:</b>\n"
            for j in sorted(wakeup_jobs, key=lambda x: x.next_run_time):
                rt = pendulum.instance(j.next_run_time)
                ft = rt.format("D MMM HH:mm", locale="en")
                ctx = j.args[0][:60] if j.args else "?"
                wakeup_list += f"⏰ {ft}: {ctx}\n   <i>ID: {j.id}</i>\n"
            prefix = wakeup_list + "\n"
        else:
            prefix = ""
        return prefix + f"⏰ Internal wake-up scheduled for {formatted_time} ({delta_str}):\n\n📌 {context}"

    def list_scheduled_notifications(self) -> str:
        """Show list of scheduled reminders."""
        jobs = [job for job in self._scheduler.get_jobs() if job.id.startswith("notification_")]
        
        if not jobs:
            return "📭 No scheduled reminders."
        
        report = "🔔 <b>Scheduled reminders:</b>\n\n"
        for job in sorted(jobs, key=lambda j: j.next_run_time):
            run_time = pendulum.instance(job.next_run_time)
            formatted_time = run_time.format("D MMM HH:mm", locale="en")
            message = job.args[0] if job.args else "?"
            report += f"⏰ {formatted_time}: {message[:50]}{'...' if len(message) > 50 else ''}\n"
            report += f"   <i>ID: {job.id}</i>\n"
        
        return report

    def cancel_notification(self, job_id: str) -> str:
        """Cancel scheduled reminder by ID."""
        job_id = job_id.strip()
        
        if not job_id:
            return "⚠️ Reminder ID is required (job_id). Use list_notifications to view IDs."
        
        try:
            self._scheduler.remove_job(job_id)
            return f"✅ Reminder canceled (ID: {job_id})"
        except Exception as e:
            return f"⚠️ Failed to cancel: {e}"


# --- Service locator via Container ---

def init_notification_system(scheduler: AsyncIOScheduler, bot: "Bot", user_id: str):
    """
    Initialize notification system.
    Creates NotificationService and registers it in container.
    """
    service = NotificationService(scheduler, bot, user_id)
    get_container().register_notification_service(service)


def get_notification_service() -> Optional[NotificationService]:
    """
    Get initialized notification service.
    Returns None if service has not been initialized.
    """
    try:
        return get_container().notification_service
    except RuntimeError:
        return None


# --- Helper time parsing function ---
def _parse_relative_time(now: pendulum.DateTime, time_str: str) -> pendulum.DateTime:
    """
    Parse relative time: +2h, +30m, +1d, +1h30m
    """
    time_str = time_str.lower().replace(" ", "")
    
    if not time_str.startswith("+"):
        raise ValueError("Relative time must start with +")
    
    time_str = time_str[1:]  # Remove +
    
    hours = 0
    minutes = 0
    days = 0
    
    # Parse days
    if "d" in time_str:
        parts = time_str.split("d")
        days = int(parts[0])
        time_str = parts[1] if len(parts) > 1 else ""
    
    # Parse hours
    if "h" in time_str:
        parts = time_str.split("h")
        hours = int(parts[0])
        time_str = parts[1] if len(parts) > 1 else ""
    
    # Parse minutes
    if "m" in time_str:
        minutes = int(time_str.replace("m", ""))
    
    return now.add(days=days, hours=hours, minutes=minutes)


# --- Wrapper functions for backward compatibility ---
# These functions delegate calls to NotificationService

async def schedule_notification_tool(args: dict) -> str:
    """
    Tool for scheduling a SIMPLE user reminder
    (backward-compatibility wrapper).

    IMPORTANT:
    - Used for one-way reminders: water, meds, timer, meeting.
    - NOT used for interactive agent follow-ups (use schedule_checkin_tool).

    Params:
    - message: Reminder text
    - time: ISO time (YYYY-MM-DDTHH:MM:SS) or relative (+2h, +30m, +1d)
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Notification system is not initialized."
    
    message = args.get("message", "")
    time_str = args.get("time", "")
    return await service.schedule_notification(message, time_str)


def list_scheduled_notifications_tool(args: dict) -> str:
    """
    Show list of scheduled reminders (backward-compatibility wrapper).
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Notification system is not initialized."
    
    return service.list_scheduled_notifications()


def cancel_notification_tool(args: dict) -> str:
    """
    Cancel scheduled reminder by ID (backward-compatibility wrapper).
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Notification system is not initialized."
    
    job_id = args.get("job_id", "")
    return service.cancel_notification(job_id)


async def schedule_checkin_tool(args: dict) -> str:
    """
    Tool for scheduling an agent check-in.

        IMPORTANT:
        - Use only when the agent should return to dialog on its own
          and ask for outcome / perform follow-up.
        - NOT a replacement for normal user reminders (use schedule_notification_tool).

    Params:
    - context: Wake-up context (agent reminder)
    - time: ISO time (YYYY-MM-DDTHH:MM:SS) or relative (+2h, +30m, +1d)
    """
    service = get_notification_service()
    if not service:
        return "⚠️ Notification system is not initialized."
    
    context = args.get("context", "")
    time_str = args.get("time", "")
    return await service.schedule_agent_wakeup(context, time_str)
