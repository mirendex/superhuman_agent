import os
import json
import asyncio
import pendulum
from typing import Optional, List, Dict, Literal
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from loguru import logger
from unittest.mock import MagicMock

from src.infrastructure.google_auth import GoogleAuthService
# Импортируем сервис уведомлений для создания чек-инов
from src.tools.notification_tools import get_notification_service

# Карта цветов Google Calendar
COLOR_MAP = {
    "sleep": "1",      # Лаванда
    "rest": "2",       # Шалфей
    "english": "3",    # Виноград
    "chores": "4",     # Фламинго
    "banana": "5",     # Банан
    "sport": "6",      # Мандарин
    "college": "7",    # Павлин
    "transport": "8",  # Графит
    "work": "9",       # Черника
    "nutrition": "10", # Базилик 
}

# Дизайн-система категорий
CATEGORY_EMOJI = {
    "work": "👔",      
    "english": "🇬🇧",    
    "college": "🎓",    
    "rest": "🍿",       
    "chores": "🏠",     
    "banana": "🍌",
    "nutrition": "🍏",
    "sport": "🏃",
    "sleep": "💤",     
    "transport": "🚗",
    "unknown": "📌"
}

# ==========================================
# SCHEMAS (PYDANTIC)
# ==========================================

# Определяем допустимые категории один раз, чтобы использовать в Literal
CategoryType = Literal[
    "work", "english", "college", "rest", "chores", 
    "banana", "sleep", "transport", "nutrition", "sport"
]

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Название задачи")
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS или YYYY-MM-DD (на весь день)")
    duration_minutes: Optional[int] = Field(None, description="Длительность (мин). Если не указана, по умолчанию 60")
    color_category: CategoryType = Field(
        ..., 
        description="Категория: work, english, college, rest, chores, banana, sleep, transport, nutrition, sport"
    )
    auto_resolve: bool = Field(True, description="Автоматически искать слот при конфликте")

class FindSlotsSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    duration_minutes: int = Field(..., description="Необходимая длительность")
    part_of_day: Literal["morning", "afternoon", "evening", "any"] = Field(
        "any", 
        description="morning (6-12), afternoon (12-18), evening (18-23), any"
    )

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")
    summary: Optional[str] = Field(None, description="Новое название")
    start_time: Optional[str] = Field(None, description="Новое время (ISO)")
    end_time: Optional[str] = Field(None, description="Новое время окончания (ISO)")
    duration_minutes: Optional[int] = Field(None, description="Новая длительность")
    color_category: Optional[CategoryType] = Field(None, description="Новая категория")

class BatchScheduleSchema(BaseModel):
    moves: List[Dict[str, str]] = Field(..., description="Список изменений: [{'event_id': '...', 'new_start_time': 'ISO...', 'new_end_time': 'ISO...'}]")

class ShiftDaySchema(BaseModel):
    source_date: str = Field(..., description="YYYY-MM-DD, какой день переносим")
    target_date: str = Field(..., description="YYYY-MM-DD, куда переносим")

class OptimizeScheduleSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    buffer_minutes: int = Field(10, description="Минимальный перерыв между задачами")

# ==========================================
# SCHEMAS ДЛЯ TASKS API
# ==========================================

class CreateTaskSchema(BaseModel):
    title: str = Field(..., description="Название задачи")
    notes: Optional[str] = Field(None, description="Описание/заметки")
    # ИЗМЕНЕНО: Теперь требуем полный ISO формат с временем
    due_datetime: Optional[str] = Field(None, description="Дедлайн с временем (ISO: YYYY-MM-DDTHH:MM:SS)")
    task_list_name: Optional[str] = Field(None, description="Имя списка задач (по умолчанию: основной)")

class UpdateTaskSchema(BaseModel):
    task_id: str = Field(..., description="ID задачи")
    title: Optional[str] = Field(None, description="Новое название")
    notes: Optional[str] = Field(None, description="Новое описание")
    # ИЗМЕНЕНО: Теперь требуем полный ISO формат с временем
    due_datetime: Optional[str] = Field(None, description="Новый дедлайн с временем (ISO: YYYY-MM-DDTHH:MM:SS)")
    completed: Optional[bool] = Field(None, description="Отметить завершенной")
    task_list_name: Optional[str] = Field(None, description="Имя списка задач")

class DeleteTaskSchema(BaseModel):
    task_id: str = Field(..., description="ID задачи")
    task_list_name: Optional[str] = Field(None, description="Имя списка задач")

class ListTasksSchema(BaseModel):
    task_list_name: Optional[str] = Field(None, description="Имя списка задач (по умолчанию: основной)")
    show_completed: bool = Field(False, description="Показывать завершённые")

# ==========================================
# МЕНЕДЖЕР КАЛЕНДАРЯ
# ==========================================

class GoogleCalendarManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(GoogleCalendarManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    @classmethod
    def disable_connection(cls) -> None:
        if cls._instance is None:
            return
        cls._instance.creds = None
        cls._instance.service = MagicMock()

    def __init__(self):
        if self._initialized:
            self._refresh_credentials()
            return
            
        self.user_tz = os.getenv("USER_TIMEZONE", "UTC")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        if self.creds:
            self.service = build('calendar', 'v3', credentials=self.creds)
        else:
            self.service = MagicMock()  # Режим для тестов/CI без токенов

    def _auth_required_message(self) -> str | None:
        self._refresh_credentials()
        if not self.creds:
            return "🔴 Google не подключен. Используй /auth для подключения."
        return None

    async def _execute_async(self, request):
        """Выполняет синхронный Google API запрос в executor, не блокируя event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    async def _get_raw_events(self, start_dt: pendulum.DateTime, end_dt: pendulum.DateTime) -> List[Dict]:
        """Получает 'сырой' список событий от Google API."""
        try:
            request = self.service.events().list(
                calendarId='primary', 
                timeMin=start_dt.isoformat(), 
                timeMax=end_dt.isoformat(),
                singleEvents=True, 
                orderBy='startTime'
            )
            events_result = await self._execute_async(request)
            return events_result.get('items', [])
        except Exception as e:
            logger.error(f"Google API Error: {e}")
            return []

    # --- 1. СПИСОК СОБЫТИЙ (С УМНЫМ ФОРМАТИРОВАНИЕМ) ---
    async def list_events(self, date_str: str, days: int = 1) -> str:
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg
            now = pendulum.now(tz=self.user_tz)
            target_start = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            fetch_start = target_start.subtract(hours=24)
            fetch_end = target_start.add(days=days).end_of('day')
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            if not events: return f"🗓 Календарь пуст с {date_str}."

            report = f"📅 СПИСОК СОБЫТИЙ (⏰ Сейчас: {now.format('HH:mm')}):\n"
            current_day = ""
            visible_events = []
            range_start_ts = target_start.timestamp()
            range_end_ts = fetch_end.timestamp()

            for event in events:
                if 'dateTime' in event['start']:
                    ev_start = pendulum.parse(event['start']['dateTime']).timestamp()
                    ev_end = pendulum.parse(event['end']['dateTime']).timestamp()
                elif 'date' in event['start']:
                    ev_start = pendulum.parse(event['start']['date']).timestamp()
                    ev_end = pendulum.parse(event['end']['date']).timestamp()
                else:
                    continue
                
                if ev_end > range_start_ts and ev_start < range_end_ts:
                    visible_events.append(event)

            for event in visible_events:
                summary = event.get('summary', 'Без названия')
                event_id = event.get('id', 'no-id')
                
                if 'date' in event['start']:
                    dt = pendulum.parse(event['start']['date'])
                    day_str = dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    report += f"[ID: {event_id}] 🛑 ЗАНЯТО ВЕСЬ ДЕНЬ | {summary}\n"
                else:
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    day_str = start_dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    
                    duration_hours = end_dt.diff(start_dt).in_hours()
                    
                    icon = "📌"
                    lower_sum = summary.lower()
                    if "сон" in lower_sum or "sleep" in lower_sum: icon = "💤"
                    elif "работ" in lower_sum or "work" in lower_sum or "код" in lower_sum: icon = "👔"
                    elif "зал" in lower_sum or "спорт" in lower_sum or "тренир" in lower_sum: icon = "🏋️‍♂️"
                    elif "универ" in lower_sum or "колледж" in lower_sum or "пар" in lower_sum: icon = "🎓"
                    elif "магазин" in lower_sum or "дом" in lower_sum or "убор" in lower_sum: icon = "🏠"
                    elif "еда" in lower_sum or "завтрак" in lower_sum or "обед" in lower_sum: icon = "🍌"
                    elif "дорог" in lower_sum or "транспорт" in lower_sum: icon = "🚗"
                    elif "english" in lower_sum or "англ" in lower_sum: icon = "🇬🇧"
                    
                    if start_dt.date() != now.date():
                        status_icon = "🕒"
                        state_mark = ""
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    elif end_dt < now:
                        status_icon = "✅"
                        state_mark = "[ЗАВЕРШЕНО]"
                        time_str = f"~{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}~"
                    elif start_dt <= now <= end_dt:
                        status_icon = "🔥"
                        state_mark = "◀️ [ИДЕТ СЕЙЧАС]"
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    else:
                        status_icon = "🕒"
                        state_mark = ""
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    
                    if duration_hours >= 24 or start_dt.day != end_dt.day:
                        report += f"[ID: {event_id}] 🛑 {icon} ДЛИТЕЛЬНОЕ (До {end_dt.format('DD.MM HH:mm')}) | <b>{summary}</b> {state_mark}\n"
                    else:
                        report += f"[ID: {event_id}] {status_icon} {time_str} | {icon} <b>{summary}</b> {state_mark}\n"
        
            return report
        except Exception as e:
            return f"Error listing events: {e}"

    # --- 1.5. КОМПАКТНЫЙ СПИСОК ---
    async def get_compact_events(self, date: str, days: int = 2, max_events: int = 15) -> str:
        """
        Возвращает компактное представление календаря для экономии токенов.
        Формат: "HH:MM-HH:MM Название" без ID, иконок и статусов.
        
        Args:
            date: Дата начала (YYYY-MM-DD)
            days: Количество дней
            max_events: Максимум событий (обрезает остальные)
        """
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg
            start = pendulum.parse(date, tz=self.user_tz).start_of('day')
            end = start.add(days=days).end_of('day')
            events = await self._get_raw_events(start, end)
            
            if not events: return "Нет событий."
            
            now = pendulum.now(self.user_tz)
            lines = []
            current_day = None
            event_count = 0
            
            for event in events:
                if event_count >= max_events:
                    remaining = len(events) - max_events
                    lines.append(f"... и ещё {remaining} событий")
                    break
                
                summary = event.get('summary', 'Без названия')[:30]
                
                if 'date' in event['start']:
                    day_str = pendulum.parse(event['start']['date']).format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    lines.append(f"  🔸 Весь день: {summary}")
                else:
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    day_str = start_dt.format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    
                    marker = "▶️" if start_dt <= now <= end_dt else "  "
                    time_range = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    lines.append(f"{marker}{time_range} {summary}")
                
                event_count += 1
            
            return "\n".join(lines)
        except Exception as e:
            return f"Ошибка: {e}"

    # --- 2. ПОИСК СЛОТОВ ---
    async def find_slots(self, args: dict) -> str:
        try:
            data = FindSlotsSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            day_start = target_date.start_of('day')
            day_end = target_date.end_of('day').subtract(hours=1)
            
            fetch_start = day_start.subtract(hours=24)
            events = await self._get_raw_events(fetch_start, day_end.add(hours=24))
            
            MANDATORY_BUFFER = 15 
            available_slots = []
            current_pointer = day_start.add(hours=7)
            
            def is_in_part(dt):
                h = dt.hour
                if data.part_of_day == "morning": return 6 <= h < 12
                if data.part_of_day == "afternoon": return 12 <= h < 18
                if data.part_of_day == "evening": return 18 <= h < 23
                return True

            blocking_intervals = []
            for event in events:
                if event.get('transparency') == 'transparent': continue
                
                if 'date' in event['start']:
                    ev_s = pendulum.parse(event['start']['date'])
                    ev_e = pendulum.parse(event['end']['date']) 
                    if ev_s <= day_end and ev_e > day_start:
                        return f"❌ Весь день {data.date} занят событием: '{event.get('summary')}'"
                
                elif 'dateTime' in event['start']:
                    s = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    e = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    if s < day_end and e > day_start:
                        blocking_intervals.append((s, e))

            blocking_intervals.sort(key=lambda x: x[0])

            for start_blk, end_blk in blocking_intervals:
                if current_pointer >= start_blk and current_pointer < end_blk:
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)
                    continue
                
                if start_blk > current_pointer:
                    gap = start_blk.diff(current_pointer).in_minutes()
                    if gap >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                        suggestion = current_pointer
                        slot_end = suggestion.add(minutes=data.duration_minutes)
                        available_slots.append(f"{suggestion.format('HH:mm')} - {slot_end.format('HH:mm')}")
                    
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)

            final_gap = day_end.diff(current_pointer).in_minutes()
            if final_gap >= data.duration_minutes and is_in_part(current_pointer):
                slot_end = current_pointer.add(minutes=data.duration_minutes)
                available_slots.append(f"{current_pointer.format('HH:mm')} - {slot_end.format('HH:mm')}")

            if not available_slots:
                return f"❌ Нет места на {data.date}."
            
            return f"✅ СЛОТЫ ({data.date}):\n" + "\n".join([f"• {s}" for s in available_slots[:5]])

        except Exception as e:
            return f"Error finding slots: {e}"

    # --- 3. СОЗДАНИЕ СОБЫТИЯ + PROACTIVE CHECK-IN ---
    def _parse_user_datetime(self, time_str: str) -> pendulum.DateTime:
        clean_time = time_str.rstrip('Z')
        has_explicit_offset = '+' in clean_time[10:] or clean_time[10:].count('-') > 0
        if has_explicit_offset:
            parsed = pendulum.parse(clean_time)
            result = parsed.in_timezone(self.user_tz)
        else:
            result = pendulum.parse(clean_time, tz=self.user_tz)
        return result

    def _is_date_only(self, time_str: str) -> bool:
        value = (time_str or "").strip()
        return "T" not in value and " " not in value

    async def create_event(self, args: dict, dry_run: bool = False):
        try:
            data = CalendarEventSchema(**args)
            is_all_day = self._is_date_only(data.start_time)
            start_dt = self._parse_user_datetime(data.start_time)
            duration = 24 * 60 if is_all_day else (data.duration_minutes or 60)

            async def check_conflict_robust(s_dt, d_min):
                e_dt = s_dt.add(minutes=d_min)
                search_start = s_dt.subtract(hours=24)
                search_end = e_dt.add(hours=24)
                events = await self._get_raw_events(search_start, search_end)
                for e in events:
                    if e.get('transparency') == 'transparent': continue
                    if 'date' in e['start']:
                        ev_start_date = pendulum.parse(e['start']['date'])
                        ev_end_date = pendulum.parse(e['end']['date']) 
                        if s_dt < ev_end_date and e_dt > ev_start_date:
                           return f"Весь день занят: {e.get('summary')}"
                    elif 'dateTime' in e['start']:
                        ev_start = pendulum.parse(e['start']['dateTime']).in_timezone(self.user_tz)
                        ev_end = pendulum.parse(e['end']['dateTime']).in_timezone(self.user_tz)
                        if s_dt < ev_end and e_dt > ev_start:
                            return f"Пересечение с: {e.get('summary')} ({ev_start.format('HH:mm')}-{ev_end.format('HH:mm')})"
                return None

            conflict_reason = await check_conflict_robust(start_dt, duration)
            actual_start = start_dt
            moved = False

            if conflict_reason:
                if not data.auto_resolve:
                    return json.dumps({
                        "status": "error",
                        "message": f"❌ Конфликт: {conflict_reason}. Используй find_slots."
                    }, ensure_ascii=False)
                found = False
                offsets = [
                    start_dt.add(days=day_offset) for day_offset in range(1, 31)
                ] if is_all_day else [
                    start_dt.add(minutes=offset) for offset in range(15, 181, 15)
                ]
                for test_start in offsets:
                    if not await check_conflict_robust(test_start, duration):
                        actual_start = test_start
                        found = True
                        moved = True
                        break
                if not found:
                    return f"❌ Не удалось найти место. Причина: {conflict_reason}."

            end_dt = actual_start.add(minutes=duration)

            # --- DRY RUN CHECK ---
            if dry_run:
                if is_all_day:
                    moved_note = f" (⚠️ Сдвиг на {actual_start.format('DD.MM')})" if moved else ""
                    return (
                        f"📅 <b>Черновик события</b>\n"
                        f"📝 <b>{data.summary}</b>\n"
                        f"🛑 Весь день: {actual_start.format('DD.MM')}\n"
                        f"🎨 Категория: {data.color_category}{moved_note}"
                    )
                moved_note = f" (⚠️ Сдвиг на {actual_start.format('HH:mm')})" if moved else ""
                return (
                    f"📅 <b>Черновик события</b>\n"
                    f"📝 <b>{data.summary}</b>\n"
                    f"🕒 {actual_start.format('DD.MM HH:mm')} - {end_dt.format('HH:mm')} ({duration} мин)\n"
                    f"🎨 Категория: {data.color_category}{moved_note}"
                )

            color_id = COLOR_MAP.get(data.color_category.lower(), "7")
            event_body = {
                'summary': data.summary,
                'description': "Created by LifeOS AI",
                'colorId': color_id
            }
            if is_all_day:
                event_body['start'] = {'date': actual_start.format('YYYY-MM-DD')}
                event_body['end'] = {'date': end_dt.format('YYYY-MM-DD')}
            else:
                event_body['start'] = {'dateTime': actual_start.isoformat(), 'timeZone': self.user_tz}
                event_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}
            request = self.service.events().insert(calendarId='primary', body=event_body)
            await self._execute_async(request)

            msg = f"✅ Записано: {data.summary} на {actual_start.format('DD.MM')} (весь день)" if is_all_day else f"✅ Записано: {data.summary} на {actual_start.format('DD.MM HH:mm')}"
            if moved:
                msg += f" (⚠️ Сдвинуто на {actual_start.format('DD.MM')}, т.к. было занято)" if is_all_day else f" (⚠️ Сдвинуто на {actual_start.format('HH:mm')}, т.к. было занято)"

            return msg

        except Exception as e:
            return f"Error create: {e}"

    # --- 4. ПРОЧИЕ ИНСТРУМЕНТЫ (UPDATE, DELETE, DENSITY) ---

    async def update_event(self, args: dict, dry_run: bool = False):
        try:
            if not args or not args.get("event_id"):
                return "⚠️ Нужен event_id. Сначала найди событие через list_calendar_events."
            data = UpdateEventSchema(**args)
            # Получаем текущее событие для показа названия
            get_request = self.service.events().get(calendarId='primary', eventId=data.event_id)
            current_event = await self._execute_async(get_request)
            event_summary = current_event.get('summary', 'Без названия')

            if dry_run:
                changes = []
                if data.summary:
                    changes.append(f"📝 Название: {event_summary} -> {data.summary}")
                else:
                    changes.append(f"📝 Событие: {event_summary}")

                old_start_raw = current_event.get('start', {}).get('dateTime', current_event.get('start', {}).get('date', '???'))
                old_end_raw = current_event.get('end', {}).get('dateTime', current_event.get('end', {}).get('date', '???'))
                old_start_dt = None
                old_end_dt = None
                try:
                    old_start_dt = pendulum.parse(old_start_raw).in_timezone(self.user_tz)
                except Exception:
                    pass
                try:
                    old_end_dt = pendulum.parse(old_end_raw).in_timezone(self.user_tz)
                except Exception:
                    pass

                new_start_dt = old_start_dt
                if data.start_time:
                    try:
                        new_start_dt = self._parse_user_datetime(data.start_time)
                    except Exception:
                        new_start_dt = old_start_dt

                old_start_str = old_start_dt.format("DD.MM HH:mm") if old_start_dt else str(old_start_raw)
                new_start_str = new_start_dt.format("DD.MM HH:mm") if new_start_dt else str(old_start_raw)

                if data.start_time and old_start_str != new_start_str:
                    changes.append(f"⏰ Время: {old_start_str} -> {new_start_str}")

                old_duration = None
                if old_start_dt and old_end_dt:
                    old_duration = old_end_dt.diff(old_start_dt).in_minutes()

                new_end_dt = old_end_dt
                if data.end_time:
                    try:
                        new_end_dt = self._parse_user_datetime(data.end_time)
                    except Exception:
                        new_end_dt = old_end_dt
                elif data.duration_minutes is not None and (new_start_dt or old_start_dt):
                    base_start = new_start_dt or old_start_dt
                    if base_start:
                        new_end_dt = base_start.add(minutes=data.duration_minutes)
                elif data.start_time and old_duration is not None and new_start_dt:
                    new_end_dt = new_start_dt.add(minutes=old_duration)

                old_end_str = old_end_dt.format("DD.MM HH:mm") if old_end_dt else str(old_end_raw)
                new_end_str = new_end_dt.format("DD.MM HH:mm") if new_end_dt else str(old_end_raw)

                if new_end_dt and old_end_dt and old_end_str != new_end_str:
                    changes.append(f"⏰ Конец: {old_end_str} -> {new_end_str}")
                if data.duration_minutes is not None and old_duration is not None and old_duration != data.duration_minutes:
                    changes.append(f"⏱ Длительность: {old_duration} мин -> {data.duration_minutes} мин")

                if data.color_category:
                    changes.append(f"🎨 Категория -> {data.color_category}")

                if len(changes) == 1:
                    changes.append("ℹ️ Изменений не обнаружено")

                return f"✏️ <b>Редактирование события</b>\n" + "\n".join(changes)

            patch_body = {}
            if data.summary: patch_body['summary'] = data.summary
            if data.color_category: patch_body['colorId'] = COLOR_MAP.get(data.color_category.lower(), "7")
            if data.start_time:
                start_dt = self._parse_user_datetime(data.start_time)
                patch_body['start'] = {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz}
                if data.duration_minutes:
                    duration = data.duration_minutes
                else:
                    if 'dateTime' in current_event['start'] and 'dateTime' in current_event['end']:
                        old_start = pendulum.parse(current_event['start']['dateTime'])
                        old_end = pendulum.parse(current_event['end']['dateTime'])
                        duration = old_end.diff(old_start).in_minutes()
                    else:
                        duration = 60
                end_dt = start_dt.add(minutes=duration)
                patch_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}
            elif data.end_time:
                end_dt = self._parse_user_datetime(data.end_time)
                patch_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}
            elif data.duration_minutes:
                if 'dateTime' in current_event['start']:
                    current_start = pendulum.parse(current_event['start']['dateTime']).in_timezone(self.user_tz)
                    new_end = current_start.add(minutes=data.duration_minutes)
                    patch_body['end'] = {'dateTime': new_end.isoformat(), 'timeZone': self.user_tz}
            request = self.service.events().patch(calendarId='primary', eventId=data.event_id, body=patch_body)
            await self._execute_async(request)
            return f"✅ Событие '{event_summary}' обновлено"
        except Exception as e:
            return f"Error update: {e}"

    async def delete_event(self, args: dict, dry_run: bool = False):
        try:
            data = DeleteEventSchema(**args)
            if dry_run:
                try:
                    get_request = self.service.events().get(calendarId='primary', eventId=data.event_id)
                    event = await self._execute_async(get_request)
                    summary = event.get('summary', 'Без названия')
                    start = event.get('start', {}).get('dateTime', event.get('start', {}).get('date', '???'))
                    try:
                        dt = pendulum.parse(start).in_timezone(self.user_tz)
                        time_str = dt.format("DD.MM HH:mm")
                    except:
                        time_str = start
                    return (
                        f"🗑️ <b>Удаление события</b>\n"
                        f"📌 <b>{summary}</b>\n"
                        f"📅 {time_str}\n\n"
                        f"⚠️ Действие необратимо."
                    )
                except Exception:
                    return f"🗑️ <b>Удаление события</b>\nID: {data.event_id}\n⚠️ (Событие не найдено, возможно уже удалено)"
            request = self.service.events().delete(calendarId='primary', eventId=data.event_id)
            await self._execute_async(request)
            return "✅ Событие удалено."
        except Exception as e:
            return f"Error delete: {e}"

    async def get_week_density(self, start_date_str: str) -> str:
        try:
            start_dt = pendulum.parse(start_date_str, tz=self.user_tz)
            end_dt = start_dt.add(days=7)
            events = await self._get_raw_events(start_dt, end_dt)
            daily_load = {start_dt.add(days=i).format('YYYY-MM-DD'): 0 for i in range(7)}
            
            for event in events:
                if 'dateTime' not in event['start']: continue
                s = pendulum.parse(event['start']['dateTime'])
                e = pendulum.parse(event['end']['dateTime'])
                day_key = s.format('YYYY-MM-DD')
                if day_key in daily_load and "sleep" not in event.get('summary', '').lower():
                    daily_load[day_key] += e.diff(s).in_minutes()

            report = []
            for date, minutes in daily_load.items():
                load_pct = min(100, int((minutes / 600) * 100))
                status = "🟢" if load_pct <= 50 else "🟡" if load_pct <= 80 else "🔴"
                d_obj = pendulum.parse(date)
                report.append(f"{d_obj.format('ddd')}: {status} {load_pct}%")
            return " | ".join(report)
        except Exception as e:
            return "Density Error"

    # --- 5. МАССОВЫЕ ОПЕРАЦИИ (BATCH, SHIFT, RESOLVE) ---

    async def batch_update_events(self, args: dict) -> str:
        try:
            data = BatchScheduleSchema(**args)
            if not data.moves: return "⚠️ Список изменений пуст."

            results = []
            def callback(request_id, response, exception):
                if exception: results.append(f"Err: {exception}")
                else: results.append("OK")

            batch = self.service.new_batch_http_request(callback=callback)
            for move in data.moves:
                patch_body = {'start': {'dateTime': move['new_start_time'], 'timeZone': self.user_tz}}
                if 'new_end_time' in move:
                    patch_body['end'] = {'dateTime': move['new_end_time'], 'timeZone': self.user_tz}
                batch.add(self.service.events().patch(calendarId='primary', eventId=move['event_id'], body=patch_body))

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, batch.execute)
            return f"✅ Успешно обновлено {len(results)} событий."
        except Exception as e:
            return f"Batch Error: {e}"

    async def shift_day_tool(self, args: dict) -> str:
        try:
            data = ShiftDaySchema(**args)
            source_dt = pendulum.parse(data.source_date, tz=self.user_tz)
            target_dt = pendulum.parse(data.target_date, tz=self.user_tz)
            
            diff_days = target_dt.diff(source_dt).in_days()
            if target_dt < source_dt: diff_days = -diff_days
            
            start_range = source_dt.start_of('day')
            end_range = source_dt.end_of('day')
            events = await self._get_raw_events(start_range, end_range)
            
            if not events: return "🤷‍♂️ Нет событий для переноса."

            batch = self.service.new_batch_http_request()
            count = 0
            
            for event in events:
                if 'dateTime' not in event['start']: continue
                old_start = pendulum.parse(event['start']['dateTime'])
                old_end = pendulum.parse(event['end']['dateTime'])
                
                new_start = old_start.add(days=diff_days)
                new_end = old_end.add(days=diff_days)
                
                body = {
                    'start': {'dateTime': new_start.isoformat(), 'timeZone': self.user_tz},
                    'end': {'dateTime': new_end.isoformat(), 'timeZone': self.user_tz}
                }
                batch.add(self.service.events().patch(calendarId='primary', eventId=event['id'], body=body))
                count += 1
            
            if count > 0:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, batch.execute)
                return f"✅ Перенесено {count} событий."
            return "Не найдено событий."
        except Exception as e:
            return f"Shift Error: {e}"

    async def resolve_overlaps(self, args: dict) -> str:
        try:
            data = OptimizeScheduleSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            fetch_start = target_date.start_of('day').subtract(hours=24)
            fetch_end = target_date.end_of('day').add(hours=24)
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            day_events = []
            start_of_day = target_date.start_of('day')
            end_of_day = target_date.end_of('day')

            for e in events:
                if 'dateTime' not in e['start']: continue
                s = pendulum.parse(e['start']['dateTime'])
                e_tm = pendulum.parse(e['end']['dateTime'])
                if s < end_of_day and e_tm > start_of_day:
                    day_events.append(e)

            if not day_events: return "Нет событий для оптимизации."

            moves = []
            sorted_events = sorted(day_events, key=lambda x: x['start']['dateTime'])
            first_end = pendulum.parse(sorted_events[0]['end']['dateTime'])
            current_pointer = first_end.add(minutes=data.buffer_minutes)

            for i in range(1, len(sorted_events)):
                event = sorted_events[i]
                ev_start = pendulum.parse(event['start']['dateTime'])
                ev_end = pendulum.parse(event['end']['dateTime'])
                duration = ev_end.diff(ev_start).in_minutes()
                
                if ev_start < current_pointer:
                    new_start = current_pointer
                    new_end = new_start.add(minutes=duration)
                    moves.append({
                        "event_id": event['id'],
                        "new_start_time": new_start.isoformat(),
                        "new_end_time": new_end.isoformat()
                    })
                    current_pointer = new_end.add(minutes=data.buffer_minutes)
                else:
                    current_pointer = ev_end.add(minutes=data.buffer_minutes)

            if not moves: return "✅ Расписание без накладок."
            return await self.batch_update_events({"moves": moves})

        except Exception as e:
            return f"Error optimizing: {e}"

# ==========================================
# МЕНЕДЖЕР GOOGLE TASKS
# ==========================================

class GoogleTasksManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(GoogleTasksManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    @classmethod
    def disable_connection(cls) -> None:
        if cls._instance is None:
            return
        cls._instance.creds = None
        cls._instance.service = MagicMock()

    def __init__(self):
        if self._initialized:
            self._refresh_credentials()
            return
            
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        if self.creds:
            self.service = build('tasks', 'v1', credentials=self.creds)
        else:
            self.service = MagicMock()

    async def _execute_async(self, request):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    def _parse_datetime(self, time_str: str) -> str:
        """Парсит строку времени в RFC3339 формат с учетом таймзоны пользователя."""
        try:
            # Пытаемся распарсить как ISO
            dt = pendulum.parse(time_str, tz=self.user_tz)
            # Google Tasks API требует формат RFC3339 (2024-01-30T15:00:00Z)
            return dt.to_rfc3339_string()
        except Exception:
            # Fallback: если пришла только дата, ставим 12:00
            dt = pendulum.parse(time_str, tz=self.user_tz).start_of('day').add(hours=12)
            return dt.to_rfc3339_string()

    async def _get_task_list_id(self, list_name: Optional[str] = None) -> str:
        if not list_name: return "@default"
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            for tl in result.get('items', []):
                if tl.get('title', '').lower() == list_name.lower():
                    return tl['id']
        except Exception:
            pass
        return "@default"

    async def list_task_lists(self) -> str:
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            lists = result.get('items', [])
            if not lists: return "📋 Списков задач не найдено."
            report = "📋 <b>Списки задач:</b>\n"
            for tl in lists:
                report += f"• {tl.get('title', 'Без названия')} [ID: {tl['id'][-8:]}]\n"
            return report
        except Exception as e:
            return f"Ошибка получения списков: {e}"

    async def list_tasks(self, args: dict) -> str:
        try:
            data = ListTasksSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=data.show_completed,
                showHidden=data.show_completed
            )
            result = await self._execute_async(request)
            tasks = result.get('items', [])
            
            if not tasks: return "📝 Активных задач нет. Все сделано! 🎉"
            
            report = "📝 <b>Задачи:</b>\n\n"
            for task in tasks:
                status_icon = "✅" if task.get('status') == 'completed' else "⬜"
                title = task.get('title', 'Без названия')
                task_id = task.get('id', '')
                
                due = task.get('due')
                due_str = ""
                if due:
                    due_date = pendulum.parse(due)
                    now = pendulum.now(tz=self.user_tz)
                    if due_date < now.start_of('day'):
                        due_str = f" ⚠️ <b>Просрочено:</b> {due_date.format('DD.MM')}"
                    elif due_date.is_same_day(now):
                        due_str = " 🔥 <b>Сегодня!</b>"
                    else:
                        due_str = f" 📅 До {due_date.format('DD.MM')}"
                
                notes = task.get('notes', '')
                notes_str = f"\n   💬 {notes[:50]}..." if notes and len(notes) > 50 else (f"\n   💬 {notes}" if notes else "")
                report += f"[ID: {task_id[-8:]}] {status_icon} <b>{title}</b>{due_str}{notes_str}\n\n"
            
            return report.strip()
        except Exception as e:
            return f"Ошибка получения задач: {e}"

    async def create_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = CreateTaskSchema(**args)
            
            # --- DRY RUN (ПРЕВЬЮ) ---
            if dry_run:
                due_info = ""
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    due_info = f"\n⏰ Время: {dt.format('DD.MM HH:mm')}"
                else:
                    due_info = "\n⏰ Время: не указано"
                
                # FIX: Выносим переменную с \n наружу, чтобы избежать SyntaxError в f-string
                notes_info = f"\n💬 {data.notes}" if data.notes else ""
                
                return (
                    f"📝 <b>Черновик задачи</b>\n"
                    f"📌 <b>{data.title}</b>"
                    f"{due_info}"
                    f"{notes_info}"
                )
            
            # --- REAL EXECUTION ---
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # Проверка дублей (оставляем старую логику)
            existing_request = self.service.tasks().list(tasklist=task_list_id, showCompleted=False, showHidden=False)
            existing_result = await self._execute_async(existing_request)
            existing_tasks = existing_result.get('items', [])
            
            new_title_lower = data.title.lower().strip()
            for task in existing_tasks:
                existing_title = task.get('title', '').lower().strip()
                if existing_title == new_title_lower:
                    return f"⚠️ Задача '<b>{task.get('title')}</b>' уже существует."
            
            task_body = {'title': data.title}
            if data.notes: task_body['notes'] = data.notes
            
            # ИЗМЕНЕНО: Обработка точного времени
            if data.due_datetime:
                task_body['due'] = self._parse_datetime(data.due_datetime)
            
            request = self.service.tasks().insert(tasklist=task_list_id, body=task_body)
            await self._execute_async(request)
            
            due_str = ""
            if data.due_datetime:
                dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                due_str = f" (⏰ {dt.format('DD.MM HH:mm')})"
                
            return f"✅ <b>Задача создана:</b> {data.title}{due_str}"
        except Exception as e:
            return f"Ошибка создания задачи: {e}"

    async def update_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = UpdateTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # Получаем текущую задачу
            get_request = self.service.tasks().get(tasklist=task_list_id, task=data.task_id)
            current_task = await self._execute_async(get_request)
            old_title = current_task.get('title', 'Без названия')

            # --- DRY RUN (ПРЕВЬЮ) ---
            if dry_run:
                changes = []
                changes.append(f"📌 Задача: {old_title}")
                if data.title: changes.append(f"✏️ Название -> {data.title}")
                if data.notes: changes.append(f"📝 Описание обновлено")
                if data.due_datetime:
                     dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                     changes.append(f"⏰ Время -> {dt.format('DD.MM HH:mm')}")
                if data.completed is not None:
                    changes.append("✅ Статус: Выполнено" if data.completed else "⬜ Статус: В работе")
                
                return f"✏️ <b>Обновление задачи</b>\n" + "\n".join(changes)

            # --- REAL EXECUTION ---
            if data.title: current_task['title'] = data.title
            if data.notes is not None: current_task['notes'] = data.notes
            
            # ИЗМЕНЕНО: Обработка точного времени
            if data.due_datetime:
                current_task['due'] = self._parse_datetime(data.due_datetime)
                
            if data.completed is not None:
                current_task['status'] = 'completed' if data.completed else 'needsAction'
                if data.completed: current_task['completed'] = pendulum.now().to_rfc3339_string()
                else: current_task.pop('completed', None)
            
            update_request = self.service.tasks().update(tasklist=task_list_id, task=data.task_id, body=current_task)
            await self._execute_async(update_request)
            
            if data.completed: return f"✅ Задача '{old_title}' отмечена выполненной!"
            return f"✅ Задача '{old_title}' обновлена."
        except Exception as e:
            return f"Ошибка обновления задачи: {e}"

    async def delete_task(self, args: dict) -> str:
        try:
            data = DeleteTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            request = self.service.tasks().delete(tasklist=task_list_id, task=data.task_id)
            await self._execute_async(request)
            return "✅ Задача удалена."
        except Exception as e:
            return f"Ошибка удаления задачи: {e}"

    async def complete_task(self, args: dict) -> str:
        args['completed'] = True
        return await self.update_task(args)
    # --- TOOL WRAPPERS ---
async def list_calendar_events_tool(args): return await GoogleCalendarManager().list_events(args.get('date'), args.get('days', 7))
async def create_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().create_event(args, **kwargs)
async def find_calendar_slots_tool(args): return await GoogleCalendarManager().find_slots(args)
async def get_calendar_density_tool(args): return await GoogleCalendarManager().get_week_density(args.get('date'))
async def update_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().update_event(args, **kwargs)
async def delete_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().delete_event(args, **kwargs)
async def batch_update_schedule_tool(args): return await GoogleCalendarManager().batch_update_events(args)
async def shift_day_schedule_tool(args): return await GoogleCalendarManager().shift_day_tool(args)
async def resolve_overlaps_tool(args): return await GoogleCalendarManager().resolve_overlaps(args)

async def list_tasks_tool(args): return await GoogleTasksManager().list_tasks(args)

# 👇 ИСПРАВЛЕНО: Добавлены **kwargs для поддержки dry_run
async def create_task_tool(args, **kwargs): return await GoogleTasksManager().create_task(args, **kwargs)
async def update_task_tool(args, **kwargs): return await GoogleTasksManager().update_task(args, **kwargs)
async def delete_task_tool(args, **kwargs): return await GoogleTasksManager().delete_task(args, **kwargs)

async def complete_task_tool(args): return await GoogleTasksManager().complete_task(args)
async def list_task_lists_tool(args): return await GoogleTasksManager().list_task_lists()