import json
import re
import pendulum
from loguru import logger
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.container import get_container
from src.tools.health_tools import GoogleFitManager
from src.tools.calendar_tools import GoogleCalendarManager, GoogleTasksManager, evaluate_schedule_drain_tool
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
        nutrition_summary = await fit_manager.get_today_nutrition_summary()

        # 2. ENERGY SCORE
        energy_score = await fit_manager.get_energy_score()

        # 3. TASKS AND CALENDAR COLLECTION
        today_calendar = await calendar.list_events(today_str, days=1) 
        tomorrow_calendar = await calendar.list_events(tomorrow_str, days=1)
        pending_tasks = await tasks_manager.list_tasks({"show_completed": False})
        active_goal = await memory.get_active_goals_context()
        
        # 4. PROMPT ASSEMBLY
        prompt = get_prompt(
            "core_agent.evening_daily_review",
            energy_score=energy_score,
            nutrition_summary=nutrition_summary,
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
    Collects physiological data + energy score + schedule drain
    and generates a personalised morning kick-off.
    """
    try:
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        user_tz = container.user_tz
        memory = container.memory
        calendar = GoogleCalendarManager()
        fit_manager = GoogleFitManager()

        now = pendulum.now(user_tz)
        today_str = now.to_date_string()

        # Collect context data
        active_goal_task = memory.get_active_goals_context()
        today_events_task = calendar.list_events(today_str, days=1)

        try:
            active_goal = await active_goal_task
        except Exception:
            active_goal = type("_", (), {"text": "No active goal."})()
        try:
            today_events = await today_events_task
        except Exception:
            today_events = "No events loaded."

        # --- Energy data collection ---
        try:
            energy_score = await fit_manager.get_energy_score()
        except Exception as e:
            logger.warning(f"Morning energy score fetch error: {e}")
            energy_score = "Energy data unavailable."

        try:
            schedule_drain = await evaluate_schedule_drain_tool({"date": today_str})
        except Exception as e:
            logger.warning(f"Morning schedule drain eval error: {e}")
            schedule_drain = "Schedule drain data unavailable."

        prompt = get_prompt(
            "core_agent.morning_motivation",
            current_time=now.format('HH:mm'),
            first_event_time=now.format('HH:mm'),
            first_event_name=event_name,
            active_goal=active_goal.text,
            today_events=today_events,
            energy_score=energy_score,
            schedule_drain=schedule_drain,
        )

        response = await agent.run(prompt)
        await bot.send_message(user_id, f"⚡ <b>Morning kick-off</b>\n\n{response}", parse_mode="HTML")

        # Schedule a follow-up nudge in 10 minutes to catch the "back to sleep" case
        scheduler = container.scheduler
        followup_time = now.add(minutes=10)
        kickoff_sent_at = pendulum.now("UTC").isoformat()
        scheduler.add_job(
            send_morning_followup_nudge,
            trigger=DateTrigger(run_date=followup_time),
            args=[event_name, kickoff_sent_at],
            id="morning_followup_nudge",
            replace_existing=True,
        )
        logger.info(f"⏰ Morning follow-up nudge scheduled at {followup_time.format('HH:mm')}.")
    except Exception as e:
        logger.error(f"Motivation send error: {e}")


async def send_morning_followup_nudge(event_name: str, kickoff_sent_at: str):
    """
    Fires ~10 minutes after the morning kick-off.
    Checks if the user replied; if not, sends a hard second nudge.
    kickoff_sent_at — ISO UTC timestamp of when the kick-off was sent.
    """
    try:
        from datetime import datetime, timezone as _tz
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        user_tz = container.user_tz
        messages_repo = container.messages_repo
        memory = container.memory

        now = pendulum.now(user_tz)
        kickoff_dt = pendulum.parse(kickoff_sent_at).in_timezone("UTC")
        kickoff_dt_naive = datetime(
            kickoff_dt.year, kickoff_dt.month, kickoff_dt.day,
            kickoff_dt.hour, kickoff_dt.minute, kickoff_dt.second,
            tzinfo=_tz.utc,
        )

        user_reply_count = await messages_repo.count_user_messages_since(kickoff_dt_naive)

        try:
            active_goal = await memory.get_active_goals_context()
            active_goal_text = active_goal.text
        except Exception:
            active_goal_text = "No active goal."

        prompt = get_prompt(
            "core_agent.morning_followup_nudge",
            current_time=now.format('HH:mm'),
            first_event_name=event_name,
            active_goal=active_goal_text,
            user_replied=user_reply_count,
        )

        response = await agent.run(prompt)
        await bot.send_message(user_id, response, parse_mode="HTML")
        logger.info(f"Morning follow-up nudge sent (user_replied={user_reply_count}).")
    except Exception as e:
        logger.error(f"Morning follow-up nudge error: {e}")


async def plan_morning_motivation():
    """PLANNER: Runs at 04:00. Finds first event (05:00-11:00) and schedules timer."""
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


async def weekly_burnout_check_job():
    """
    Sunday Burnout Protector.

    Analyses the 14-day energy trend and, if burnout risk is detected,
    asks the agent to warn the user and propose a Recovery Day.
    The agent's response goes through _extract_approval so the user
    gets Confirm / Cancel buttons in Telegram.
    """
    try:
        logger.info("🛡️ Starting weekly burnout check...")
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        energy_repo = container.energy_state_repo

        # 1. Fetch 14-day trend
        trend = await energy_repo.get_14_days_trend()
        if not trend:
            logger.info("No energy data — skipping burnout check.")
            return

        # 2. Compute heuristics
        recent_5 = trend[-5:]  # last 5 days

        # Subjective feel average (only entries that have a value)
        subj_values = [r.subjective_feel for r in recent_5 if r.subjective_feel is not None]
        avg_subjective = sum(subj_values) / len(subj_values) if subj_values else None

        # Base score average
        score_values = [r.base_score for r in recent_5 if r.base_score is not None]
        avg_base_score = sum(score_values) / len(score_values) if score_values else None

        # HRV declining trend (compare first half vs second half of 14 days)
        hrv_values = [r.hrv_rmssd for r in trend if r.hrv_rmssd is not None]
        hrv_declining = False
        if len(hrv_values) >= 6:
            mid = len(hrv_values) // 2
            first_half_avg = sum(hrv_values[:mid]) / mid
            second_half_avg = sum(hrv_values[mid:]) / (len(hrv_values) - mid)
            if first_half_avg > 0 and (first_half_avg - second_half_avg) / first_half_avg > 0.10:
                hrv_declining = True

        # 3. Evaluate burnout risk
        risk_signals = []
        if avg_subjective is not None and avg_subjective <= 2.5:
            risk_signals.append(f"Avg subjective energy over last 5 days: {avg_subjective:.1f}/5 (≤ 2.5)")
        if avg_base_score is not None and avg_base_score < 40:
            risk_signals.append(f"Avg Energy Score over last 5 days: {avg_base_score:.0f}/100 (< 40)")
        if hrv_declining:
            risk_signals.append("HRV RMSSD shows a >10% decline over the past 14 days")

        if not risk_signals:
            logger.info("✅ No burnout risk detected. All clear.")
            return

        # 4. Build trend summary for agent context
        trend_lines = []
        for r in trend:
            parts = [f"{r.date}: score={r.base_score}"]
            if r.subjective_feel is not None:
                parts.append(f"feel={r.subjective_feel}/5")
            if r.hrv_rmssd is not None:
                parts.append(f"HRV={r.hrv_rmssd:.1f}")
            if r.schedule_drain:
                parts.append(f"drain={r.schedule_drain}")
            trend_lines.append(", ".join(parts))

        risk_report = "\n".join(f"⚠️ {s}" for s in risk_signals)
        trend_report = "\n".join(trend_lines)

        # 5. Send SYSTEM_EVENT to agent
        prompt = (
            "SYSTEM_EVENT: 🚨 BURNOUT RISK DETECTED\n\n"
            f"RISK SIGNALS:\n{risk_report}\n\n"
            f"14-DAY ENERGY TREND:\n{trend_report}\n\n"
            "YOUR TASK (Coach Mode — MANDATORY ACTIONS):\n"
            "1. Write a caring but direct message to the user explaining the burnout risk, "
            "citing the specific signals above.\n"
            "2. Call `create_calendar_event` to create an all-day event '🛑 RECOVERY DAY' "
            "on the nearest free weekday (check calendar first with list_calendar_events). "
            "Use color_category='rest'.\n"
            "3. Suggest 2–3 concrete recovery actions (walk, nap, light reading, social time).\n"
            "4. Remind the user that rest is productive — it prevents multi-week crashes."
        )

        response = await agent.run(prompt)

        # 6. Extract approval tags and send to user
        final_text, approval_ids, batch_id = _extract_approval(
            f"🛡️ <b>Burnout Protection Report</b>\n\n{response}"
        )
        await safe_send_message(bot, user_id, final_text)

        if approval_ids:
            pending_actions_repo = container.pending_actions_repo
            system_state_repo = container.system_state_repo
            first_id = approval_ids[0]
            remaining_ids = approval_ids[1:]
            action = await pending_actions_repo.get_action(first_id)
            preview = action.preview_text if action else "Recovery Day draft created."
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
        logger.error(f"Error in weekly_burnout_check_job: {e}")