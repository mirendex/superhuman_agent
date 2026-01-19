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
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS")
    duration_minutes: int = Field(..., description="Длительность (мин)")
    color_category: CategoryType = Field(  # <--- Используем строгий Literal вместо str
        ..., 
        description="Категория: work, english, college, rest, chores, banana, sleep, transport, nutrition, sport"
    )
    auto_resolve: bool = Field(True, description="Автоматически искать слот при конфликте")

class FindSlotsSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    duration_minutes: int = Field(..., description="Необходимая длительность")
    part_of_day: Literal["morning", "afternoon", "evening", "any"] = Field( # <--- Тоже ужесточим
        "any", 
        description="morning (6-12), afternoon (12-18), evening (18-23), any"
    )

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")
    summary: Optional[str] = Field(None, description="Новое название")
    start_time: Optional[str] = Field(None, description="Новое время (ISO)")
    duration_minutes: Optional[int] = Field(None, description="Новая длительность")
    color_category: Optional[CategoryType] = Field(None, description="Новая категория") # <--- Optional Literal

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
    due_date: Optional[str] = Field(None, description="Дедлайн (YYYY-MM-DD)")
    task_list_name: Optional[str] = Field(None, description="Имя списка задач (по умолчанию: основной)")

class UpdateTaskSchema(BaseModel):
    task_id: str = Field(..., description="ID задачи")
    title: Optional[str] = Field(None, description="Новое название")
    notes: Optional[str] = Field(None, description="Новое описание")
    due_date: Optional[str] = Field(None, description="Новый дедлайн (YYYY-MM-DD)")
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
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.creds = GoogleAuthService.get_credentials()
        
        if self.creds:
            self.service = build('calendar', 'v3', credentials=self.creds)
        else:
            self.service = MagicMock()  # Режим для тестов/CI без токенов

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
            # 1. Получаем текущее время для сравнения
            now = pendulum.now(tz=self.user_tz)
            
            target_start = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            # Загружаем события немного шире, чтобы поймать те, что начались раньше
            fetch_start = target_start.subtract(hours=24)
            fetch_end = target_start.add(days=days).end_of('day')
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            
            if not events: return f"🗓 Календарь пуст с {date_str}."

            report = f"📅 СПИСОК СОБЫТИЙ (⏰ Сейчас: {now.format('HH:mm')}):\n"
            current_day = ""
            
            # Фильтруем события, которые реально пересекаются с запрошенным диапазоном
            visible_events = []
            range_start_ts = target_start.timestamp()
            range_end_ts = fetch_end.timestamp()

            for event in events:
                # Определение времени начала и конца события
                if 'dateTime' in event['start']:
                    ev_start = pendulum.parse(event['start']['dateTime']).timestamp()
                    ev_end = pendulum.parse(event['end']['dateTime']).timestamp()
                elif 'date' in event['start']:
                    ev_start = pendulum.parse(event['start']['date']).timestamp()
                    # Google Calendar 'end.date' is exclusive (next day)
                    ev_end = pendulum.parse(event['end']['date']).timestamp()
                else:
                    continue
                
                # Проверка пересечения с целевым диапазоном
                if ev_end > range_start_ts and ev_start < range_end_ts:
                    visible_events.append(event)

            for event in visible_events:
                summary = event.get('summary', 'Без названия')
                event_id = event.get('id', 'no-id')
                
                if 'date' in event['start']:
                    # All-day event
                    dt = pendulum.parse(event['start']['date'])
                    day_str = dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    report += f"[ID: {event_id}] 🛑 ЗАНЯТО ВЕСЬ ДЕНЬ | {summary}\n"
                else:
                    # Timed event
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    # Группировка по дням (по началу события)
                    day_str = start_dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    
                    duration_hours = end_dt.diff(start_dt).in_hours()
                    
                    # Умное определение иконки категории
                    icon = "📌"  # Дефолт
                    lower_sum = summary.lower()
                    if "сон" in lower_sum or "sleep" in lower_sum:
                        icon = "💤"
                    elif "работ" in lower_sum or "work" in lower_sum or "код" in lower_sum:
                        icon = "👔"
                    elif "зал" in lower_sum or "спорт" in lower_sum or "тренир" in lower_sum:
                        icon = "🏋️‍♂️"
                    elif "универ" in lower_sum or "колледж" in lower_sum or "пар" in lower_sum:
                        icon = "🎓"
                    elif "магазин" in lower_sum or "дом" in lower_sum or "убор" in lower_sum:
                        icon = "🏠"
                    elif "еда" in lower_sum or "завтрак" in lower_sum or "обед" in lower_sum:
                        icon = "🍌"
                    elif "дорог" in lower_sum or "транспорт" in lower_sum:
                        icon = "🚗"
                    elif "english" in lower_sum or "англ" in lower_sum:
                        icon = "🇬🇧"
                    
                    # 🔥 ОПРЕДЕЛЕНИЕ ВРЕМЕННОГО СТАТУСА
                    if end_dt < now:
                        # Прошлое
                        status_icon = "✅"
                        state_mark = "[ЗАВЕРШЕНО]"
                        time_str = f"~{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}~"
                    elif start_dt <= now <= end_dt:
                        # Текущее
                        status_icon = "🔥"
                        state_mark = "◀️ [ИДЕТ СЕЙЧАС]"
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    else:
                        # Будущее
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

    # --- 1.5. КОМПАКТНЫЙ СПИСОК (для контекста LLM) ---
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
            start = pendulum.parse(date, tz=self.user_tz).start_of('day')
            end = start.add(days=days).end_of('day')
            events = await self._get_raw_events(start, end)
            
            if not events:
                return "Нет событий."
            
            now = pendulum.now(self.user_tz)
            lines = []
            current_day = None
            event_count = 0
            
            for event in events:
                if event_count >= max_events:
                    remaining = len(events) - max_events
                    lines.append(f"... и ещё {remaining} событий")
                    break
                
                summary = event.get('summary', 'Без названия')[:30]  # Обрезаем длинные названия
                
                if 'date' in event['start']:
                    # All-day event
                    day_str = pendulum.parse(event['start']['date']).format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    lines.append(f"  🔸 Весь день: {summary}")
                else:
                    # Timed event
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    day_str = start_dt.format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    
                    # Маркер текущего события
                    marker = "▶️" if start_dt <= now <= end_dt else "  "
                    time_range = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    lines.append(f"{marker}{time_range} {summary}")
                
                event_count += 1
            
            return "\n".join(lines)
        except Exception as e:
            return f"Ошибка: {e}"

    # --- 2. ПОИСК СЛОТОВ (FIND SLOTS) ---
    async def find_slots(self, args: dict) -> str:
        try:
            data = FindSlotsSchema(**args)
            
            # 🔥 FIX: Загружаем события за 24 часа ДО, чтобы увидеть длинные хвосты
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            day_start = target_date.start_of('day')
            day_end = target_date.end_of('day').subtract(hours=1)
            
            fetch_start = day_start.subtract(hours=24)
            events = await self._get_raw_events(fetch_start, day_end.add(hours=24))
            
            MANDATORY_BUFFER = 15 
            available_slots = []
            
            # Рабочий курсор начинается с 7 утра (или позже, если сейчас уже день)
            current_pointer = day_start.add(hours=7)
            
            # Функция проверки, подходит ли время суток
            def is_in_part(dt):
                h = dt.hour
                if data.part_of_day == "morning": return 6 <= h < 12
                if data.part_of_day == "afternoon": return 12 <= h < 18
                if data.part_of_day == "evening": return 18 <= h < 23
                return True

            # Фильтруем события, которые пересекают наш день
            blocking_intervals = []
            for event in events:
                if event.get('transparency') == 'transparent': continue # Игнорируем "Свободен"
                
                if 'date' in event['start']:
                    # Если событие "Весь день" пересекает нашу дату - день убит
                    ev_s = pendulum.parse(event['start']['date'])
                    ev_e = pendulum.parse(event['end']['date']) # Exclusive
                    # Проверяем пересечение [ev_s, ev_e) с [day_start, day_end]
                    if ev_s <= day_end and ev_e > day_start:
                        return f"❌ Весь день {data.date} занят событием: '{event.get('summary')}'"
                
                elif 'dateTime' in event['start']:
                    s = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    e = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    if s < day_end and e > day_start:
                        blocking_intervals.append((s, e))

            # Сортируем интервалы по времени начала
            blocking_intervals.sort(key=lambda x: x[0])

            # Ищем окна
            for start_blk, end_blk in blocking_intervals:
                # Если курсор уже "внутри" события, сдвигаем его на конец
                if current_pointer >= start_blk and current_pointer < end_blk:
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)
                    continue
                
                # Если событие еще не началось, проверяем дырку
                if start_blk > current_pointer:
                    gap = start_blk.diff(current_pointer).in_minutes()
                    if gap >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                        suggestion = current_pointer
                        slot_end = suggestion.add(minutes=data.duration_minutes)
                        available_slots.append(f"{suggestion.format('HH:mm')} - {slot_end.format('HH:mm')}")
                    
                    # Сдвигаем курсор за это событие
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)

            # Проверка хвоста дня (после последнего события)
            final_gap = day_end.diff(current_pointer).in_minutes()
            if final_gap >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                available_slots.append(f"{current_pointer.format('HH:mm')} - ...")

            if not available_slots:
                return f"❌ Нет места на {data.date} (учел буферы и длительные события)."
            
            return (
                f"✅ СЛОТЫ ({data.date}):\n" + 
                "\n".join([f"• {s}" for s in available_slots[:5]])
            )

        except Exception as e:
            return f"Error finding slots: {e}"

    # --- 3. СОЗДАНИЕ СОБЫТИЯ (С УМНОЙ ПРОВЕРКОЙ) ---
    def _parse_user_datetime(self, time_str: str) -> pendulum.DateTime:
        """
        Умный парсинг времени от LLM/пользователя.
        
        LLM часто добавляет 'Z' (UTC) по привычке, но пользователь имеет в виду
        ЛОКАЛЬНОЕ время. Поэтому:
        - Удаляем trailing 'Z' и интерпретируем как локальное время
        - Если есть явный offset (+XX:XX), конвертируем в user_tz
        """
        # Удаляем Z — LLM часто добавляет его ошибочно
        clean_time = time_str.rstrip('Z')
        
        # Проверяем, есть ли явный offset (не Z, а +XX:XX или -XX:XX после даты)
        # Пример: 2026-01-16T20:00:00+01:00
        has_explicit_offset = '+' in clean_time[10:] or clean_time[10:].count('-') > 0
        
        if has_explicit_offset:
            # Есть явный offset — парсим и конвертируем в user_tz
            parsed = pendulum.parse(clean_time)
            result = parsed.in_timezone(self.user_tz)
        else:
            # Нет offset — считаем локальным временем пользователя
            result = pendulum.parse(clean_time, tz=self.user_tz)
        
        logger.debug(f"[Calendar] Parse: '{time_str}' -> '{result}' (user_tz={self.user_tz})")
        return result

    async def create_event(self, args: dict):
        try:
            data = CalendarEventSchema(**args)
            
            # Парсим время с умной обработкой таймзоны
            start_dt = self._parse_user_datetime(data.start_time)
            duration = data.duration_minutes
            
            # 🔥 FIX: Внутренняя функция проверки с расширенным диапазоном
            async def check_conflict_robust(s_dt, d_min):
                e_dt = s_dt.add(minutes=d_min)
                # Ищем события, которые начались за 24 часа до нашего слота (для ловли длинных)
                search_start = s_dt.subtract(hours=24)
                search_end = e_dt.add(hours=24)
                
                events = await self._get_raw_events(search_start, search_end)
                
                for e in events:
                    if e.get('transparency') == 'transparent': continue
                    
                    # Логика для All-Day
                    if 'date' in e['start']:
                        # Google all-day end date is exclusive (next day 00:00)
                        ev_start_date = pendulum.parse(e['start']['date'])
                        ev_end_date = pendulum.parse(e['end']['date']) 
                        
                        # Проверяем, попадает ли наш слот внутрь диапазона дат
                        # s_dt (DateTime) нужно сравнить с Date.
                        # Если начало слота < конец события И конец слота > начало события
                        if s_dt < ev_end_date and e_dt > ev_start_date:
                             return f"Весь день занят: {e.get('summary')}"
                    
                    # Логика для Timed
                    elif 'dateTime' in e['start']:
                        ev_start = pendulum.parse(e['start']['dateTime']).in_timezone(self.user_tz)
                        ev_end = pendulum.parse(e['end']['dateTime']).in_timezone(self.user_tz)
                        
                        # Строгое пересечение
                        if s_dt < ev_end and e_dt > ev_start:
                            return f"Пересечение с: {e.get('summary')} ({ev_start.format('HH:mm')}-{ev_end.format('HH:mm')})"
                            
                return None

            # 1. Проверяем желаемое время
            conflict_reason = await check_conflict_robust(start_dt, duration)
            actual_start = start_dt
            moved = False

            if conflict_reason:
                if not data.auto_resolve:
                    return json.dumps({
                        "status": "error",
                        "message": f"❌ Конфликт: {conflict_reason}. Используй find_slots."
                    }, ensure_ascii=False)
                
                # Попытка найти окно (сдвиг +15 мин, до 3 часов вперед)
                found = False
                for offset in range(15, 181, 15):
                    test_start = start_dt.add(minutes=offset)
                    if not await check_conflict_robust(test_start, duration):
                        actual_start = test_start
                        found = True
                        moved = True
                        break
                
                if not found:
                    return f"❌ Не удалось найти место. Причина: {conflict_reason} (и далее занято)."

            # 2. Создаем событие
            end_dt = actual_start.add(minutes=duration)
            color_id = COLOR_MAP.get(data.color_category.lower(), "7")

            event_body = {
                'summary': data.summary,
                'description': "Created by LifeOS AI",
                'start': {'dateTime': actual_start.isoformat(), 'timeZone': self.user_tz},
                'end': {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz},
                'colorId': color_id
            }
            request = self.service.events().insert(calendarId='primary', body=event_body)
            await self._execute_async(request)
            
            msg = f"✅ Записано: {data.summary} на {actual_start.format('DD.MM HH:mm')}"
            if moved:
                msg += f" (⚠️ Время сдвинуто на {actual_start.format('HH:mm')}, т.к. исходное было занято!)"
            
            return msg

        except Exception as e:
            return f"Error create: {e}"

    # --- 4. ПРОЧИЕ ИНСТРУМЕНТЫ (UPDATE, DELETE, DENSITY) ---

    async def update_event(self, args: dict):
        """Обновляет событие, СОХРАНЯЯ длительность при изменении времени."""
        try:
            data = UpdateEventSchema(**args)
            
            # 🔥 FIX: Сначала получаем текущее событие, чтобы сохранить длительность
            get_request = self.service.events().get(calendarId='primary', eventId=data.event_id)
            current_event = await self._execute_async(get_request)
            
            patch_body = {}
            if data.summary: 
                patch_body['summary'] = data.summary
            if data.color_category: 
                patch_body['colorId'] = COLOR_MAP.get(data.color_category.lower(), "7")
            
            if data.start_time:
                start_dt = self._parse_user_datetime(data.start_time)
                patch_body['start'] = {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz}
                
                # Определяем новую длительность
                if data.duration_minutes:
                    # Явно указана новая длительность
                    duration = data.duration_minutes
                else:
                    # 🔥 FIX: Сохраняем ТЕКУЩУЮ длительность события
                    if 'dateTime' in current_event['start'] and 'dateTime' in current_event['end']:
                        old_start = pendulum.parse(current_event['start']['dateTime'])
                        old_end = pendulum.parse(current_event['end']['dateTime'])
                        duration = old_end.diff(old_start).in_minutes()
                    else:
                        duration = 60  # Fallback: 1 час по умолчанию
                
                end_dt = start_dt.add(minutes=duration)
                patch_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}
            
            elif data.duration_minutes:
                # Только длительность изменилась, пересчитываем end на основе текущего start
                if 'dateTime' in current_event['start']:
                    current_start = pendulum.parse(current_event['start']['dateTime']).in_timezone(self.user_tz)
                    new_end = current_start.add(minutes=data.duration_minutes)
                    patch_body['end'] = {'dateTime': new_end.isoformat(), 'timeZone': self.user_tz}
            
            request = self.service.events().patch(calendarId='primary', eventId=data.event_id, body=patch_body)
            await self._execute_async(request)
            
            # Формируем информативный ответ
            changes = []
            if data.summary: changes.append(f"название: '{data.summary}'")
            if data.start_time: changes.append(f"время: {start_dt.format('DD.MM HH:mm')}")
            if data.duration_minutes: changes.append(f"длит.: {data.duration_minutes} мин")
            if data.color_category: changes.append(f"категория: {data.color_category}")
            
            changes_str = ", ".join(changes) if changes else "параметры"
            return f"✅ Событие обновлено ({changes_str})"
        except Exception as e:
            return f"Error update: {e}"

    async def delete_event(self, args: dict):
        try:
            data = DeleteEventSchema(**args)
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
                
                # Игнорируем сон при подсчете нагрузки
                if day_key in daily_load and "sleep" not in event.get('summary', '').lower():
                    daily_load[day_key] += e.diff(s).in_minutes()

            report = []
            for date, minutes in daily_load.items():
                load_pct = min(100, int((minutes / 600) * 100)) # 600 мин = 10 часов актива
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
            # Загружаем с запасом для проверки длинных событий
            fetch_start = target_date.start_of('day').subtract(hours=24)
            fetch_end = target_date.end_of('day').add(hours=24)
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            # Оставляем только те, что реально внутри целевого дня и имеют время
            day_events = []
            
            start_of_day = target_date.start_of('day')
            end_of_day = target_date.end_of('day')

            for e in events:
                if 'dateTime' not in e['start']: continue
                s = pendulum.parse(e['start']['dateTime'])
                e_tm = pendulum.parse(e['end']['dateTime'])
                # Пересечение с целевым днем
                if s < end_of_day and e_tm > start_of_day:
                    day_events.append(e)

            if not day_events: return "Нет событий для оптимизации."

            moves = []
            sorted_events = sorted(day_events, key=lambda x: x['start']['dateTime'])
            
            # Начинаем курсор с конца первого события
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
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.creds = GoogleAuthService.get_credentials()
        
        if self.creds:
            self.service = build('tasks', 'v1', credentials=self.creds)
        else:
            self.service = MagicMock()

    async def _execute_async(self, request):
        """Выполняет синхронный Google API запрос в executor, не блокируя event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    async def _get_task_list_id(self, list_name: Optional[str] = None) -> str:
        """Получает ID списка задач по имени или возвращает основной (@default)."""
        if not list_name:
            return "@default"
        
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            for tl in result.get('items', []):
                if tl.get('title', '').lower() == list_name.lower():
                    return tl['id']
        except Exception as e:
            logger.error(f"Error getting task lists: {e}")
        
        return "@default"

    async def list_task_lists(self) -> str:
        """Возвращает список всех списков задач."""
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            lists = result.get('items', [])
            
            if not lists:
                return "📋 Списков задач не найдено."
            
            report = "📋 <b>Списки задач:</b>\n"
            for tl in lists:
                report += f"• {tl.get('title', 'Без названия')} [ID: {tl['id'][-8:]}]\n"
            return report
        except Exception as e:
            return f"Ошибка получения списков: {e}"

    async def list_tasks(self, args: dict) -> str:
        """Возвращает список задач."""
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
            
            if not tasks:
                return "📝 Активных задач нет. Все сделано! 🎉"
            
            report = "📝 <b>Задачи:</b>\n\n"
            
            for task in tasks:
                status_icon = "✅" if task.get('status') == 'completed' else "⬜"
                title = task.get('title', 'Без названия')
                task_id = task.get('id', '')
                
                # Дедлайн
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
                
                # Заметки
                notes = task.get('notes', '')
                notes_str = f"\n   💬 {notes[:50]}..." if notes and len(notes) > 50 else (f"\n   💬 {notes}" if notes else "")
                
                report += f"[ID: {task_id[-8:]}] {status_icon} <b>{title}</b>{due_str}{notes_str}\n\n"
            
            return report.strip()
        except Exception as e:
            return f"Ошибка получения задач: {e}"

    async def create_task(self, args: dict) -> str:
        """Создает новую задачу с проверкой на дубликаты."""
        try:
            data = CreateTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # 🔥 FIX: Проверка на дубликаты в списке задач
            existing_request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=False,
                showHidden=False
            )
            existing_result = await self._execute_async(existing_request)
            existing_tasks = existing_result.get('items', [])
            
            # Проверяем похожие задачи (без учёта регистра)
            new_title_lower = data.title.lower().strip()
            for task in existing_tasks:
                existing_title = task.get('title', '').lower().strip()
                # Точное совпадение или очень похожее (одно содержит другое)
                if existing_title == new_title_lower:
                    return f"⚠️ Задача '<b>{task.get('title')}</b>' уже существует в списке. Дубликат не создан."
                # Проверка на очень похожие (более 80% совпадения)
                if len(existing_title) > 5 and len(new_title_lower) > 5:
                    # Простая проверка: одна строка содержится в другой
                    if existing_title in new_title_lower or new_title_lower in existing_title:
                        return f"⚠️ Похожая задача '<b>{task.get('title')}</b>' уже есть. Дубликат не создан."
            
            task_body = {
                'title': data.title,
            }
            
            if data.notes:
                task_body['notes'] = data.notes
            
            if data.due_date:
                # Google Tasks API требует дату в формате RFC3339 UTC
                # Важно: используем полдень UTC чтобы избежать сдвига на предыдущий день
                due_dt = pendulum.parse(data.due_date, tz=self.user_tz).start_of('day')
                # Конвертируем в UTC и ставим полдень, чтобы не было сдвига дня
                task_body['due'] = f"{due_dt.format('YYYY-MM-DD')}T12:00:00.000Z"
            
            request = self.service.tasks().insert(tasklist=task_list_id, body=task_body)
            await self._execute_async(request)
            
            due_info = f" (До {data.due_date})" if data.due_date else ""
            return f"✅ <b>Задача создана:</b> {data.title}{due_info}"
        except Exception as e:
            return f"Ошибка создания задачи: {e}"

    async def update_task(self, args: dict) -> str:
        """Обновляет существующую задачу."""
        try:
            data = UpdateTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # Получаем текущую задачу
            get_request = self.service.tasks().get(tasklist=task_list_id, task=data.task_id)
            task = await self._execute_async(get_request)
            
            if data.title:
                task['title'] = data.title
            if data.notes is not None:
                task['notes'] = data.notes
            if data.due_date:
                # Google Tasks API требует дату в формате RFC3339 UTC
                due_dt = pendulum.parse(data.due_date, tz=self.user_tz).start_of('day')
                task['due'] = f"{due_dt.format('YYYY-MM-DD')}T12:00:00.000Z"
            if data.completed is not None:
                task['status'] = 'completed' if data.completed else 'needsAction'
                if data.completed:
                    task['completed'] = pendulum.now().to_rfc3339_string()
                else:
                    task.pop('completed', None)
            
            update_request = self.service.tasks().update(tasklist=task_list_id, task=data.task_id, body=task)
            await self._execute_async(update_request)
            
            if data.completed:
                return f"✅ Задача отмечена выполненной!"
            return f"✅ Задача обновлена."
        except Exception as e:
            return f"Ошибка обновления задачи: {e}"

    async def delete_task(self, args: dict) -> str:
        """Удаляет задачу."""
        try:
            data = DeleteTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            request = self.service.tasks().delete(tasklist=task_list_id, task=data.task_id)
            await self._execute_async(request)
            return "✅ Задача удалена."
        except Exception as e:
            return f"Ошибка удаления задачи: {e}"

    async def complete_task(self, args: dict) -> str:
        """Отмечает задачу выполненной."""
        args['completed'] = True
        return await self.update_task(args)


# --- TOOL WRAPPERS (CALENDAR) ---
async def list_calendar_events_tool(args): return await GoogleCalendarManager().list_events(args.get('date'), args.get('days', 7))
async def create_calendar_event_tool(args): return await GoogleCalendarManager().create_event(args)
async def find_calendar_slots_tool(args): return await GoogleCalendarManager().find_slots(args)
async def get_calendar_density_tool(args): return await GoogleCalendarManager().get_week_density(args.get('date'))
async def update_calendar_event_tool(args): return await GoogleCalendarManager().update_event(args)
async def delete_calendar_event_tool(args): return await GoogleCalendarManager().delete_event(args)
async def batch_update_schedule_tool(args): return await GoogleCalendarManager().batch_update_events(args)
async def shift_day_schedule_tool(args): return await GoogleCalendarManager().shift_day_tool(args)
async def resolve_overlaps_tool(args): return await GoogleCalendarManager().resolve_overlaps(args)

# --- TOOL WRAPPERS (TASKS) ---
async def list_tasks_tool(args): return await GoogleTasksManager().list_tasks(args)
async def create_task_tool(args): return await GoogleTasksManager().create_task(args)
async def update_task_tool(args): return await GoogleTasksManager().update_task(args)
async def delete_task_tool(args): return await GoogleTasksManager().delete_task(args)
async def complete_task_tool(args): return await GoogleTasksManager().complete_task(args)
async def list_task_lists_tool(args): return await GoogleTasksManager().list_task_lists()