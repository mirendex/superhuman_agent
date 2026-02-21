import json
import re
import pendulum
from loguru import logger
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.container import get_container
from src.tools.health_tools import GoogleFitManager, get_health_data_tool
from src.tools.calendar_tools import GoogleCalendarManager, GoogleTasksManager
from src.prompts import get_prompt
from src.utils.formatting import safe_send_message
from src.keyboards import get_confirmation_keyboard

def _extract_approval(text: str):
    """Return (text_without_tag, approval_ids, batch_id) if approval tag exists."""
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

async def evening_daily_review():
    """Smart evening cycle."""
    try:
        logger.info("Starting Smart Evening Review...")
        
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        user_tz = container.user_tz
        
        now = pendulum.now(user_tz)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        # Instantiate managers here
        fit_manager = GoogleFitManager()
        tasks_manager = GoogleTasksManager()
        calendar = GoogleCalendarManager()
        memory = container.memory
        
        # 1. PHYSIOLOGY COLLECTION
        sleep_raw = await fit_manager.get_last_night_sleep()
        sleep_hours = 0
        try:
            sleep_match = re.search(r"(\d{1,2})", sleep_raw or "")
            sleep_hours = int(sleep_match.group(1)) if sleep_match else 7
        except Exception:
            sleep_hours = 7
        
        recovery_text = await fit_manager.get_recovery_status()
        nutrition_summary = await fit_manager.get_today_nutrition_summary()
        steps_data = await get_health_data_tool({"metric_type": "steps", "date": "today"})
        
        # 2. "BODY BATTERY" ESTIMATION
        battery_status = "🔋 NORMAL"
        battery_advice = ""
        
        if sleep_hours < 5:
            battery_status = "🪫 CRITICAL LOW"
            battery_advice = "Critical sleep deficit. Tomorrow do only top-priority work. Sleep NOW."
        elif sleep_hours < 6.5:
            battery_status = "🔋 LOW CHARGE"
            battery_advice = "Sleep deficit. Reduce cognitive load."
        elif "elevated" in recovery_text.lower() or "high" in recovery_text.lower():
            battery_status = "⚠️ STRESSED"
            battery_advice = "Sleep is acceptable, but pulse is high. Body may be under stress or illness."
        elif "below normal" in recovery_text.lower() or "lower than normal" in recovery_text.lower():
            battery_status = "⚡ HIGH CHARGE"
            battery_advice = "Excellent recovery. You can handle complex tasks."

        # 3. TASKS AND CALENDAR COLLECTION
        today_calendar = await calendar.list_events(today_str, days=1) 
        tomorrow_calendar = await calendar.list_events(tomorrow_str, days=1)
        pending_tasks = await tasks_manager.list_tasks({"show_completed": False})
        active_goal = await memory.get_active_goals_context()
        
        # 4. PROMPT ASSEMBLY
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
            active_goal=active_goal.text
        )
        
        response = await agent.run(prompt)
        final_text, approval_ids, batch_id = _extract_approval(
            f"🌙 <b>Evening Command Brief</b>\n\n{response}"
        )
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
        
    except Exception as e:
        logger.error(f"Error in evening_daily_review: {e}")

async def weekly_review_job():
    """Weekly review job."""
    try:
        logger.info("Starting weekly_review_job...")
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id

        prompt = get_prompt("strategist.weekly_review_system_event")
        response = await agent.run(prompt)
        final_text, approval_ids, batch_id = _extract_approval(
            f"📊 <b>Weekly Results</b>\n\n{response}"
        )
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
    except Exception as e:
        logger.error(f"Error in weekly_review_job: {e}")

async def monthly_review_job():
    """Monthly strategic review job."""
    try:
        logger.info("Starting Monthly Review...")
        container = get_container()
        agent = container.strategist
        bot = container.bot
        user_id = container.user_id

        # 1. Define time range (previous month)
        now = pendulum.now(container.user_tz)
        start_of_last_month = now.subtract(months=1).start_of('month')
        end_of_last_month = now.subtract(months=1).end_of('month')
        days_in_month = start_of_last_month.days_in_month

        # 2. Initialize tools
        calendar = GoogleCalendarManager()
        tasks_manager = GoogleTasksManager()
        fit_manager = GoogleFitManager()

        # 3. FACT COLLECTION (Context Injection)
        events = await calendar.list_events(
            start_of_last_month.to_date_string(),
            days=days_in_month
        )

        all_tasks = await tasks_manager.list_tasks({"show_completed": True})

        avg_sleep = await fit_manager.get_avg_sleep(days=days_in_month)
        avg_steps = await fit_manager.get_avg_steps(days=days_in_month)
        health_stats = (
            f"Average sleep: {avg_sleep}\n"
            f"Average steps: {avg_steps}"
        )

        current_goals = await container.memory.get_active_goals_context()
        roadmap_json = await container.goals_repo.get_active_goal()
        roadmap_str = (
            json.dumps(roadmap_json.to_dict(), ensure_ascii=False, indent=2)
            if roadmap_json else "No active roadmap."
        )

        # 4. Build rich context
        prompt_context = f"""
    REPORT PERIOD: {start_of_last_month.to_date_string()} — {end_of_last_month.to_date_string()}

    1. STRATEGIC GOALS (what was planned):
{current_goals.text}

    2. ROADMAP (plan):
{roadmap_str}

    3. CALENDAR (where time went):
{events}

    4. COMPLETED TASKS (output):
{all_tasks}

    5. HEALTH:
{health_stats}
"""

        # 5. Run reasoning pass
        system_prompt = get_prompt("strategist.monthly_review_system_event")
        response = await agent._ask_llm_text(
            system_prompt,
            f"DATA CONTEXT:\n{prompt_context}"
        )

        final_text, approval_ids, batch_id = _extract_approval(
            f"🗓 <b>Monthly Strategic Report</b>\n\n{response}"
        )
        await safe_send_message(
            bot,
            user_id,
            final_text,
        )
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

    except Exception as e:
        logger.error(f"Monthly review failed: {e}")

async def send_motivation_now(event_name: str):
    """
    EXECUTOR: Runs at exact event time (or fallback 07:00).
    Collects physiological data + context and generates a personalised kick-off.
    """
    try:
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        user_tz = container.user_tz
        memory = container.memory
        calendar = GoogleCalendarManager()

        now = pendulum.now(user_tz)

        # Collect context data
        active_goal_task = memory.get_active_goals_context()
        today_events_task = calendar.list_events(now.to_date_string(), days=1)

        try:
            active_goal = await active_goal_task
        except Exception:
            active_goal = type("_", (), {"text": "No active goal."})()
        try:
            today_events = await today_events_task
        except Exception:
            today_events = "No events loaded."

        prompt = get_prompt(
            "core_agent.morning_motivation",
            current_time=now.format('HH:mm'),
            first_event_time=now.format('HH:mm'),
            first_event_name=event_name,
            active_goal=active_goal.text,
            today_events=today_events,
        )

        response = await agent.run(prompt)
        await bot.send_message(user_id, f"⚡ <b>Morning kick-off</b>\n\n{response}", parse_mode="HTML")
    except Exception as e:
        logger.error(f"Motivation send error: {e}")

async def plan_morning_motivation():
    """
    PLANNER: Runs at 04:00.
    Finds first event (05:00-08:00) and schedules timer.
    """
    try:
        logger.info("📅 Planning morning wake-up...")
        container = get_container()
        user_tz = container.user_tz
        scheduler = container.scheduler
        calendar = GoogleCalendarManager()
        
        now = pendulum.now(user_tz)
        
        # Search window: 05:00 - 11:00
        search_start = now.replace(hour=5, minute=0, second=0, microsecond=0)
        search_end = now.replace(hour=11, minute=0, second=0, microsecond=0)
        
        # Fetch raw event data
        raw_events = await calendar._get_raw_events(search_start, search_end)
        
        target_event = None
        target_time = None
        
        for event in raw_events:
            if 'dateTime' not in event.get('start', {}):
                continue
                
            summary = event.get('summary', '').lower()
            if 'sleep' in summary:
                continue
                
            start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(user_tz)
            
            # If event is inside target window
            if search_start <= start_dt <= search_end:
                # Keep earliest event
                if target_time is None or start_dt < target_time:
                    target_time = start_dt
                    target_event = event.get('summary', 'Early wake-up')

        if target_time:
            logger.info(f"⏰ Found event '{target_event}' at {target_time.format('HH:mm')}. Scheduling timer.")
            
            # Schedule one-time job at exact event time
            scheduler.add_job(
                send_motivation_now,
                trigger=DateTrigger(run_date=target_time),
                args=[target_event],
                id="dynamic_morning_wakeup",
                replace_existing=True
            )
        else:
            # Fallback: no early event found — fire at 07:00 with a generic label
            fallback_time = now.replace(hour=7, minute=0, second=0, microsecond=0)
            if fallback_time > now:
                logger.info("🔕 No events in 05:00-11:00 window. Scheduling fallback motivation at 07:00.")
                scheduler.add_job(
                    send_motivation_now,
                    trigger=DateTrigger(run_date=fallback_time),
                    args=["Morning start"],
                    id="dynamic_morning_wakeup",
                    replace_existing=True
                )
            else:
                logger.info("🔕 No events in 05:00-11:00 window and 07:00 already passed. Motivation skipped.")
            
    except Exception as e:
        logger.error(f"Morning motivation scheduling error: {e}")