import os
import pendulum
from typing import Optional
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger

SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/calendar.events',
    'https://www.googleapis.com/auth/fitness.activity.read',
    'https://www.googleapis.com/auth/fitness.sleep.read',
    'https://www.googleapis.com/auth/fitness.nutrition.write'
]

# Обновленный список категорий
CATEGORIES = [
    "work",      # Черника (Работа, IT, Tech)
    "english",   # Виноград (Английский)
    "college",   # По умолчанию/Peacock (Колледж, Учеба)
    "rest",      # Шалфей (Отдых, Развлечения)
    "sleep",     # Лаванда (Сон)
    "banana",    # Банан (Проснуться, Утро)
    "transport", # Графит (Дорога)
    "chores"     # Фламинго (Быт, Врачи, Обследования)
]

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Название задачи")
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS")
    duration_minutes: int = Field(..., description="Длительность (мин)")
    color_category: str = Field("work", description=f"Категория: {', '.join(CATEGORIES)}")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")
    summary: Optional[str] = Field(None, description="Новое название")
    start_time: Optional[str] = Field(None, description="Новое время начала (ISO)")
    duration_minutes: Optional[int] = Field(None, description="Новая длительность")

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события")

class GoogleCalendarManager:
    def __init__(self):
        self.creds = self._authenticate()
        self.service = build('calendar', 'v3', credentials=self.creds)
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        
        # --- НОВАЯ КАРТА ЦВЕТОВ ---
        self.COLOR_MAP = {
            "sleep": "1",      # Lavender (Лаванда) - Сон
            "rest": "2",       # Sage (Шалфей) - Отдых, Кино
            "english": "3",    # Grape (Виноград) - Английский
            "chores": "4",     # Flamingo (Фламинго) - Быт, Врачи
            "banana": "5",     # Banana (Банан) - Утро, Проснуться
            "college": "7",    # Peacock (Павлин) - Колледж (Цвет по умолчанию)
            "transport": "8",  # Graphite (Графит) - Дорога
            "work": "9",       # Blueberry (Черника) - Работа, IT, Tech study
        }

    def _authenticate(self):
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

    def _check_overlap(self, start_dt: pendulum.DateTime, end_dt: pendulum.DateTime) -> Optional[str]:
        day_start = start_dt.start_of('day').isoformat()
        day_end = start_dt.end_of('day').isoformat()
        
        events_result = self.service.events().list(
            calendarId='primary', timeMin=day_start, timeMax=day_end,
            singleEvents=True, orderBy='startTime'
        ).execute()
        
        new_start_utc = start_dt.in_timezone('UTC')
        new_end_utc = end_dt.in_timezone('UTC')

        for event in events_result.get('items', []):
            if 'dateTime' not in event['start']: continue
            
            ev_start = pendulum.parse(event['start']['dateTime']).in_timezone('UTC')
            ev_end = pendulum.parse(event['end']['dateTime']).in_timezone('UTC')
            
            if new_start_utc < ev_end and new_end_utc > ev_start:
                summary = event.get('summary', 'Без названия')
                local_start = ev_start.in_timezone(self.user_tz).format('HH:mm')
                local_end = ev_end.in_timezone(self.user_tz).format('HH:mm')
                return f"Конфликт с '{summary}' ({local_start}-{local_end})"
        return None

    def list_events(self, date_str: str, days: int = 7) -> str:
        try:
            start_date = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            end_date = start_date.add(days=days).end_of('day')
            events_result = self.service.events().list(
                calendarId='primary', timeMin=start_date.isoformat(), 
                timeMax=end_date.isoformat(), singleEvents=True, orderBy='startTime'
            ).execute()
            
            events = events_result.get('items', [])
            if not events: return f"🗓 Календарь пуст с {date_str} на {days} дн."

            report = f"📅 РАСПИСАНИЕ (IDs включены):\n"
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
                    duration = end_dt.diff(dt).in_minutes()
                    report += f"[ID: {event_id}] {dt.format('HH:mm')}-{end_dt.format('HH:mm')} ({duration} мин) | {summary}\n"
            return report
        except Exception as e:
            return f"Error: {e}"

    def create_event(self, args: dict):
        try:
            data = CalendarEventSchema(**args)
            start_dt = pendulum.parse(data.start_time, tz=self.user_tz)
            end_dt = start_dt.add(minutes=data.duration_minutes)
            
            conflict_msg = self._check_overlap(start_dt, end_dt)
            if conflict_msg:
                return f"❌ ОШИБКА: Время занято! {conflict_msg}. Выбери другое."

            event_body = {
                'summary': data.summary,
                'description': "Created by LifeOS AI",
                'start': {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz},
                'end': {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz},
                'colorId': self.COLOR_MAP.get(data.color_category.lower(), "7") # 7 - Default (Peacock)
            }
            self.service.events().insert(calendarId='primary', body=event_body).execute()
            return f"✅ Создано: {data.summary} ({start_dt.format('HH:mm')})"
        except Exception as e:
            return f"Error create: {e}"

    def update_event(self, args: dict):
        try:
            data = UpdateEventSchema(**args)
            current_event = self.service.events().get(calendarId='primary', eventId=data.event_id).execute()
            if not current_event: return "❌ Событие не найдено."
            
            event_body = {}
            if data.summary: event_body['summary'] = data.summary
            
            start_dt = None
            if data.start_time or data.duration_minutes:
                if data.start_time:
                    start_dt = pendulum.parse(data.start_time, tz=self.user_tz)
                else:
                    start_dt = pendulum.parse(current_event['start']['dateTime']).in_timezone(self.user_tz)
                
                if data.duration_minutes:
                    duration = data.duration_minutes
                else:
                    old_s = pendulum.parse(current_event['start']['dateTime'])
                    old_e = pendulum.parse(current_event['end']['dateTime'])
                    duration = old_e.diff(old_s).in_minutes()
                
                end_dt = start_dt.add(minutes=duration)
                event_body['start'] = {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz}
                event_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}

            updated_event = self.service.events().patch(calendarId='primary', eventId=data.event_id, body=event_body).execute()
            return f"✏️ Обновлено: {updated_event.get('summary')}"
        except Exception as e:
            return f"Ошибка обновления: {e}"

    def delete_event(self, args: dict):
        try:
            data = DeleteEventSchema(**args)
            self.service.events().delete(calendarId='primary', eventId=data.event_id).execute()
            return "🗑 Событие удалено."
        except Exception as e:
            return f"Ошибка удаления: {e}"

# Wrappers
def list_calendar_events_tool(args): return GoogleCalendarManager().list_events(args.get('date'), args.get('days', 7))
def create_calendar_event_tool(args): return GoogleCalendarManager().create_event(args)
def update_calendar_event_tool(args): return GoogleCalendarManager().update_event(args)
def delete_calendar_event_tool(args): return GoogleCalendarManager().delete_event(args)