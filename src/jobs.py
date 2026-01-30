import pendulum
from loguru import logger
from apscheduler.triggers.date import DateTrigger

from src.infrastructure.container import get_container
from src.tools.health_tools import GoogleFitManager, get_health_data_tool
from src.tools.calendar_tools import GoogleCalendarManager, GoogleTasksManager
from src.prompts import get_prompt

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
            active_goal=active_goal
        )
        
        response = await agent.run(prompt)
        await bot.send_message(user_id, f"🌙 <b>Вечерний Штаб</b>\n\n{response}")
        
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
        await bot.send_message(user_id, f"📊 <b>Итоги недели</b>\n\n{response}")
    except Exception as e:
        logger.error(f"Ошибка в weekly_review_job: {e}")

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
            active_goal=active_goal,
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