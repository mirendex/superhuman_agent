import os
import json
import pendulum
from typing import Optional, List, Dict
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger
from unittest.mock import MagicMock

SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/calendar.events',
    'https://www.googleapis.com/auth/fitness.activity.read',
    'https://www.googleapis.com/auth/fitness.sleep.read',
    'https://www.googleapis.com/auth/fitness.nutrition.write'
]

# Допустимые ключи категорий
CATEGORIES = [
    "work",      # Черника (ID 9)
    "english",   # Виноград (ID 3)
    "college",   # Павлин (ID 7)
    "rest",      # Шалфей (ID 2)
    "sleep",     # Лаванда (ID 1)
    "banana",    # Банан (ID 5)
    "transport", # Графит (ID 8)
    "chores"     # Фламинго (ID 4)
]

# --- SCHEMAS ---

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Название задачи")
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS")
    duration_minutes: int = Field(..., description="Длительность (мин)")
    color_category: str = Field(
        ..., 
        description="Категория: work, english, college, rest, chores, banana, sleep, transport"
    )

class FindSlotsSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    duration_minutes: int = Field(..., description="Необходимая длительность")
    part_of_day: str = Field("any", description="morning (6-12), afternoon (12-18), evening (18-23), any")

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")
    summary: Optional[str] = Field(None, description="Новое название")
    start_time: Optional[str] = Field(None, description="Новое время (ISO)")
    duration_minutes: Optional[int] = Field(None, description="Новая длительность")
    color_category: Optional[str] = Field(None, description="Новая категория")

class BatchScheduleSchema(BaseModel):
    moves: List[Dict[str, str]] = Field(..., description="Список изменений: [{'event_id': '...', 'new_start_time': 'ISO...', 'new_end_time': 'ISO...'}]")

class ShiftDaySchema(BaseModel):
    source_date: str = Field(..., description="YYYY-MM-DD, какой день переносим")
    target_date: str = Field(..., description="YYYY-MM-DD, куда переносим")

class OptimizeScheduleSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    buffer_minutes: int = Field(10, description="Минимальный перерыв между задачами")

# --- MANAGER ---

class GoogleCalendarManager:
    def __init__(self):
        self.creds = self._authenticate()
        
        # Если авторизация удалась — строим сервис, если нет — создаем "пустышку"
        if self.creds:
            self.service = build('calendar', 'v3', credentials=self.creds)
        else:
            self.service = MagicMock()  # CI/CD режим
            
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        
        self.COLOR_MAP = {
            "sleep": "1", "rest": "2", "english": "3",
            "chores": "4", "banana": "5", "college": "7",
            "transport": "8", "work": "9",
        }

    def _authenticate(self):
        # 1. Защита для CI/CD
        if not os.path.exists('credentials.json') and not os.path.exists('token.json'):
            logger.warning("⚠️ Credentials not found. Using MOCK service (CI/Test Mode).")
            return None

        creds = None
        if os.path.exists('token.json'):
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except:
                    if os.path.exists('token.json'): os.remove('token.json')
                    return self._authenticate()
            else:
                flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)
                creds = flow.run_local_server(port=0)
            with open('token.json', 'w') as token:
                token.write(creds.to_json())
        return creds

    def _get_raw_events(self, start_dt: pendulum.DateTime, end_dt: pendulum.DateTime) -> List[Dict]:
        events_result = self.service.events().list(
            calendarId='primary', 
            timeMin=start_dt.isoformat(), 
            timeMax=end_dt.isoformat(),
            singleEvents=True, 
            orderBy='startTime'
        ).execute()
        return events_result.get('items', [])

    # --- 1. FIND SLOTS (UPDATED WITH BUFFERS) ---
    def find_slots(self, args: dict) -> str:
        try:
            data = FindSlotsSchema(**args)
            day_start = pendulum.parse(data.date, tz=self.user_tz).start_of('day').add(hours=7) # Старт дня в 7 утра
            day_end = pendulum.parse(data.date, tz=self.user_tz).end_of('day').subtract(hours=1)
            
            # ЖЕСТКИЙ БУФЕР 15 минут, чтобы агент не лепил задачи впритык
            MANDATORY_BUFFER = 15 
            
            events = self._get_raw_events(day_start, day_end)
            available_slots = []
            
            # Начинаем поиск
            current_pointer = day_start

            def is_in_part(dt):
                h = dt.hour
                if data.part_of_day == "morning": return 6 <= h < 12
                if data.part_of_day == "afternoon": return 12 <= h < 18
                if data.part_of_day == "evening": return 18 <= h < 23
                return True

            for event in events:
                if event.get('transparency') == 'transparent': continue
                if 'dateTime' not in event['start']: continue
                
                ev_start = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                ev_end = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                
                # Проверяем промежуток между pointer и началом следующего события
                # Вычитаем буфер из доступного времени
                gap_minutes = ev_start.diff(current_pointer).in_minutes()
                
                # Эффективный гэп должен вмещать задачу + буфер
                if gap_minutes >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                    # Предлагаем слот с учетом буфера в начале
                    start_suggestion = current_pointer.add(minutes=5) # Маленький отступ от предыдущей
                    end_suggestion = start_suggestion.add(minutes=data.duration_minutes)
                    
                    slot_str = f"{start_suggestion.format('HH:mm')} - {end_suggestion.format('HH:mm')}"
                    available_slots.append(slot_str)
                
                if ev_end > current_pointer:
                    current_pointer = ev_end

            # Проверка хвоста дня
            final_gap = day_end.diff(current_pointer).in_minutes()
            if final_gap >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                start_suggestion = current_pointer.add(minutes=5)
                available_slots.append(f"{start_suggestion.format('HH:mm')} - ...")

            if not available_slots:
                return f"❌ Нет места на {data.date} (с учетом буферов {MANDATORY_BUFFER} мин)."
            
            return (
                f"✅ ЛУЧШИЕ СЛОТЫ ({data.date}):\n" + 
                "\n".join([f"• {s}" for s in available_slots[:4]]) + 
                "\n(Учтены буферы на отдых/дорогу)"
            )
        except Exception as e:
            return f"Error finding slots: {e}"

    # --- 2. LIST EVENTS ---
    def list_events(self, date_str: str, days: int = 7) -> str:
        try:
            start_date = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            end_date = start_date.add(days=days).end_of('day')
            events = self._get_raw_events(start_date, end_date)
            
            if not events: return f"🗓 Календарь пуст с {date_str}."

            report = f"📅 СПИСОК (ID нужен для удаления/изменения):\n"
            current_day = ""
            for event in events:
                start = event['start'].get('dateTime', event['start'].get('date'))
                event_id = event['id']
                summary = event.get('summary', 'Без названия')
                dt = pendulum.parse(start).in_timezone(self.user_tz)
                day_str = dt.format("DD.MM (dddd)")
                
                if day_str != current_day:
                    report += f"\n=== {day_str} ===\n"
                    current_day = day_str
                
                if 'date' in event['start']:
                    report += f"[ID: {event_id}] (Весь день) {summary}\n"
                else:
                    end = event['end'].get('dateTime')
                    end_dt = pendulum.parse(end).in_timezone(self.user_tz)
                    report += f"[ID: {event_id}] {dt.format('HH:mm')}-{end_dt.format('HH:mm')} | {summary}\n"
            return report
        except Exception as e:
            return f"Error: {e}"

    # --- 3. DENSITY CHECK ---
    def get_week_density(self, start_date_str: str) -> str:
        try:
            start_dt = pendulum.parse(start_date_str, tz=self.user_tz)
            end_dt = start_dt.add(days=7)
            events = self._get_raw_events(start_dt, end_dt)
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

    # --- 4. CRUD OPERATIONS ---

    def create_event(self, args: dict):
        try:
            data = CalendarEventSchema(**args)
            start_dt = pendulum.parse(data.start_time, tz=self.user_tz)
            end_dt = start_dt.add(minutes=data.duration_minutes)
            
            # Конфликт-чекер
            events = self._get_raw_events(start_dt, end_dt)
            for e in events:
                e_start = pendulum.parse(e['start'].get('dateTime', start_dt.isoformat()))
                e_end = pendulum.parse(e['end'].get('dateTime', end_dt.isoformat()))
                if start_dt < e_end and end_dt > e_start:
                    return json.dumps({"status": "error", "message": f"Конфликт с '{e.get('summary')}'."})

            # Выбор ID цвета по категории
            color_id = self.COLOR_MAP.get(data.color_category.lower(), "7") # По умолчанию Павлин (College/Default)

            event_body = {
                'summary': data.summary,
                'description': "Created by LifeOS AI",
                'start': {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz},
                'end': {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz},
                'colorId': color_id
            }
            self.service.events().insert(calendarId='primary', body=event_body).execute()
            return f"✅ Создано: {data.summary} в {start_dt.format('HH:mm')}"
        except Exception as e:
            return f"Error create: {e}"

    def update_event(self, args: dict):
        try:
            data = UpdateEventSchema(**args)
            patch_body = {}
            if data.summary: patch_body['summary'] = data.summary
            if data.color_category: 
                patch_body['colorId'] = self.COLOR_MAP.get(data.color_category.lower(), "7")
            
            if data.start_time:
                start_dt = pendulum.parse(data.start_time, tz=self.user_tz)
                patch_body['start'] = {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz}
                if data.duration_minutes:
                    end_dt = start_dt.add(minutes=data.duration_minutes)
                    patch_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}

            self.service.events().patch(calendarId='primary', eventId=data.event_id, body=patch_body).execute()
            return f"✅ Обновлено событие (ID {data.event_id[-4:]})"
        except Exception as e:
            return f"Error update: {e}"

    def delete_event(self, args: dict):
        try:
            data = DeleteEventSchema(**args)
            self.service.events().delete(calendarId='primary', eventId=data.event_id).execute()
            return "✅ Событие удалено."
        except Exception as e:
            return f"Error delete: {e}"

    # --- 5. BATCH OPERATIONS & OPTIMIZATION ---

    def batch_update_events(self, args: dict) -> str:
        """Применяет список изменений за ОДИН запрос."""
        try:
            data = BatchScheduleSchema(**args)
            if not data.moves: return "⚠️ Список изменений пуст."

            results = []
            def callback(request_id, response, exception):
                if exception: results.append(f"Error {request_id}: {exception}")
                else: results.append(f"Updated {request_id}")

            batch = self.service.new_batch_http_request(callback=callback)
            
            for move in data.moves:
                event_id = move['event_id']
                new_start = move.get('new_start_time')
                
                patch_body = {
                    'start': {'dateTime': new_start, 'timeZone': self.user_tz}
                }
                if 'new_end_time' in move:
                    patch_body['end'] = {'dateTime': move['new_end_time'], 'timeZone': self.user_tz}
                
                batch.add(self.service.events().patch(calendarId='primary', eventId=event_id, body=patch_body))

            batch.execute()
            return f"✅ Успешно обновлено {len(results)} событий одной командой."
        except Exception as e:
            return f"Batch Error: {e}"

    def shift_day_tool(self, args: dict) -> str:
        """Переносит ВСЕ события с одной даты на другую."""
        try:
            data = ShiftDaySchema(**args)
            source_dt = pendulum.parse(data.source_date, tz=self.user_tz)
            target_dt = pendulum.parse(data.target_date, tz=self.user_tz)
            
            diff_days = target_dt.diff(source_dt).in_days()
            if target_dt < source_dt: diff_days = -diff_days
            
            start_range = source_dt.start_of('day')
            end_range = source_dt.end_of('day')
            events = self._get_raw_events(start_range, end_range)
            
            if not events: return "🤷‍♂️ Нет событий для переноса."

            def callback(request_id, response, exception): pass

            batch = self.service.new_batch_http_request(callback=callback)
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
                batch.execute()
                return f"✅ Перенесено {count} событий с {data.source_date} на {data.target_date}."
            return "Не найдено событий для переноса."

        except Exception as e:
            return f"Shift Error: {e}"

    def resolve_overlaps(self, args: dict) -> str:
        """
        Автоматически 'чинит' расписание: убирает накладки и добавляет буферы.
        Работает как 'Тетрис' - сдвигает конфликтующие задачи вниз.
        """
        try:
            data = OptimizeScheduleSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            start_range = target_date.start_of('day')
            end_range = target_date.end_of('day')
            
            # Получаем события
            events = self._get_raw_events(start_range, end_range)
            # Фильтруем только события с конкретным временем (не all-day)
            timed_events = [e for e in events if 'dateTime' in e['start']]
            
            if not timed_events:
                return "Нет событий для оптимизации."

            moves = []
            # Сортируем строго по времени начала
            sorted_events = sorted(timed_events, key=lambda x: x['start']['dateTime'])
            
            # Курсор, указывающий, когда заканчивается предыдущая задача
            # Начинаем с окончания первой задачи
            first_end = pendulum.parse(sorted_events[0]['end']['dateTime'])
            current_pointer = first_end.add(minutes=data.buffer_minutes)

            for i in range(1, len(sorted_events)):
                event = sorted_events[i]
                ev_start = pendulum.parse(event['start']['dateTime'])
                ev_end = pendulum.parse(event['end']['dateTime'])
                duration = ev_end.diff(ev_start).in_minutes()
                
                # Если текущая задача начинается РАНЬШЕ, чем указатель (накладка)
                # ИЛИ если разрыв меньше буфера
                if ev_start < current_pointer:
                    # Рассчитываем новое время
                    new_start = current_pointer
                    new_end = new_start.add(minutes=duration)
                    
                    moves.append({
                        "event_id": event['id'],
                        "new_start_time": new_start.isoformat(),
                        "new_end_time": new_end.isoformat()
                    })
                    
                    # Сдвигаем указатель
                    current_pointer = new_end.add(minutes=data.buffer_minutes)
                else:
                    # Если накладки нет, просто обновляем указатель на конец текущей задачи + буфер
                    current_pointer = ev_end.add(minutes=data.buffer_minutes)

            if not moves:
                return "✅ Расписание уже идеальное! Накладок нет."

            # Вызываем существующий batch_update
            return self.batch_update_events({"moves": moves})

        except Exception as e:
            return f"Error optimizing: {e}"

# Wrappers
def list_calendar_events_tool(args): return GoogleCalendarManager().list_events(args.get('date'), args.get('days', 7))
def create_calendar_event_tool(args): return GoogleCalendarManager().create_event(args)
def find_calendar_slots_tool(args): return GoogleCalendarManager().find_slots(args)
def get_calendar_density_tool(args): return GoogleCalendarManager().get_week_density(args.get('date'))
def update_calendar_event_tool(args): return GoogleCalendarManager().update_event(args)
def delete_calendar_event_tool(args): return GoogleCalendarManager().delete_event(args)
def batch_update_schedule_tool(args): return GoogleCalendarManager().batch_update_events(args)
def shift_day_schedule_tool(args): return GoogleCalendarManager().shift_day_tool(args)
def resolve_overlaps_tool(args): return GoogleCalendarManager().resolve_overlaps(args)