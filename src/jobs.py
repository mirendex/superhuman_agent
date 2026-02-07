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

async def evening_daily_review():
    """Умный вечерний цикл."""
    try:
        logger.info("Запуск Smart Evening Review...")
        
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id
        user_tz = container.user_tz
        
        now = pendulum.now(user_tz)
        today_str = now.to_date_string()
        tomorrow_str = now.add(days=1).to_date_string()
        
        # Инстанцируем менеджеры здесь
        fit_manager = GoogleFitManager()
        tasks_manager = GoogleTasksManager()
        calendar = GoogleCalendarManager()
        memory = container.memory
        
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
        pending_tasks = await tasks_manager.list_tasks({"show_completed": False})
        active_goal = await memory.get_active_goals_context()
        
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
            active_goal=active_goal.text
        )
        
        response = await agent.run(prompt)
        final_text, approval_ids, batch_id = _extract_approval(
            f"🌙 <b>Вечерний Штаб</b>\n\n{response}"
        )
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
        
    except Exception as e:
        logger.error(f"Ошибка в evening_daily_review: {e}")

async def weekly_review_job():
    """Еженедельное ревью."""
    try:
        logger.info("Запуск weekly_review_job...")
        container = get_container()
        agent = container.core_agent
        bot = container.bot
        user_id = container.user_id

        prompt = get_prompt("strategist.weekly_review_system_event")
        response = await agent.run(prompt)
        final_text, approval_ids, batch_id = _extract_approval(
            f"📊 <b>Итоги недели</b>\n\n{response}"
        )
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
    except Exception as e:
        logger.error(f"Ошибка в weekly_review_job: {e}")

async def monthly_review_job():
    """Ежемесячное стратегическое ревью."""
    try:
        logger.info("Запуск Monthly Review...")
        container = get_container()
        agent = container.strategist
        bot = container.bot
        user_id = container.user_id

        # 1. Определяем временные рамки (прошлый месяц)
        now = pendulum.now(container.user_tz)
        start_of_last_month = now.subtract(months=1).start_of('month')
        end_of_last_month = now.subtract(months=1).end_of('month')
        days_in_month = start_of_last_month.days_in_month

        # 2. Инициализируем инструменты
        calendar = GoogleCalendarManager()
        tasks_manager = GoogleTasksManager()
        fit_manager = GoogleFitManager()

        # 3. СБОР ФАКТОВ (Context Injection)
        events = await calendar.list_events(
            start_of_last_month.to_date_string(),
            days=days_in_month
        )

        all_tasks = await tasks_manager.list_tasks({"show_completed": True})

        avg_sleep = await fit_manager.get_avg_sleep(days=days_in_month)
        avg_steps = await fit_manager.get_avg_steps(days=days_in_month)
        health_stats = (
            f"Средний сон: {avg_sleep}\n"
            f"Средние шаги: {avg_steps}"
        )

        current_goals = await container.memory.get_active_goals_context()
        roadmap_json = await container.goals_repo.get_active_goal()
        roadmap_str = (
            json.dumps(roadmap_json.to_dict(), ensure_ascii=False, indent=2)
            if roadmap_json else "Нет активной дорожной карты."
        )

        # 4. Формирование "толстого" контекста
        prompt_context = f"""
ОТЧЕТНЫЙ ПЕРИОД: {start_of_last_month.to_date_string()} — {end_of_last_month.to_date_string()}

1. СТРАТЕГИЧЕСКИЕ ЦЕЛИ (Что планировали):
{current_goals.text}

2. ДОРОЖНАЯ КАРТА (План):
{roadmap_str}

3. КАЛЕНДАРЬ (Куда ушло время):
{events}

4. ВЫПОЛНЕННЫЕ ЗАДАЧИ (Результат):
{all_tasks}

5. ЗДОРОВЬЕ:
{health_stats}
"""

        # 5. Запуск мыслительного процесса
        system_prompt = get_prompt("strategist.monthly_review_system_event")
        response = await agent._ask_llm_text(
            system_prompt,
            f"КОНТЕКСТ ДАННЫХ:\n{prompt_context}"
        )

        final_text, approval_ids, batch_id = _extract_approval(
            f"🗓 <b>Стратегический отчет за месяц</b>\n\n{response}"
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

    except Exception as e:
        logger.error(f"Monthly review failed: {e}")

async def send_motivation_now(event_name: str):
    """
    ИСПОЛНИТЕЛЬ: Запускается в точное время события.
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
        active_goal = await memory.get_active_goals_context()
        today_events = await calendar.list_events(now.to_date_string(), days=1)

        prompt = get_prompt(
            "core_agent.morning_motivation",
            current_time=now.format('HH:mm'),
            first_event_time=now.format('HH:mm'), # Событие происходит прямо сейчас
            first_event_name=event_name,
            active_goal=active_goal.text,
            today_events=today_events
        )

        response = await agent.run(prompt)
        await bot.send_message(user_id, f"☀️ <b>Доброе утро!</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка отправки мотивации: {e}")

async def plan_morning_motivation():
    """
    ПЛАНИРОВЩИК: Запускается в 04:00.
    Ищет первое событие (05:00-08:00) и ставит таймер.
    """
    try:
        logger.info("📅 Планирование утреннего подъёма...")
        container = get_container()
        user_tz = container.user_tz
        scheduler = container.scheduler
        calendar = GoogleCalendarManager()
        
        now = pendulum.now(user_tz)
        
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
                
            start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(user_tz)
            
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