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
    'https://www.googleapis.com/auth/fitness.sleep.read'
]

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Название задачи")
    description: Optional[str] = Field(None, description="Детали")
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS")
    duration_minutes: int = Field(..., description="Длительность (мин)")
    color_category: str = Field("work", description="work, health, english, study, rest")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события из list_calendar_events")
    summary: Optional[str] = Field(None, description="Новое название")
    start_time: Optional[str] = Field(None, description="Новое время начала (ISO)")
    duration_minutes: Optional[int] = Field(None, description="Новая длительность")

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="ID события для удаления")

class GoogleCalendarManager:
    def __init__(self):
        self.creds = self._authenticate()
        self.service = build('calendar', 'v3', credentials=self.creds)
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Moscow")
        
        self.COLOR_MAP = {
            "sleep": "1", "rest": "2", "english": "3", 
            "morning": "5", "work": "9", "health": "10", "study": "4"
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

    def list_events(self, date_str: str, days: int = 7) -> str:
        try:
            start_date = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            end_date = start_date.add(days=days).end_of('day')
            
            events_result = self.service.events().list(
                calendarId='primary', 
                timeMin=start_date.isoformat(), 
                timeMax=end_date.isoformat(),
                singleEvents=True, orderBy='startTime'
            ).execute()
            
            events = events_result.get('items', [])
            if not events: 
                return f"🗓 Календарь пуст с {date_str} на {days} дн."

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
                    # Считаем длительность для удобства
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
            
            event_body = {
                'summary': data.summary,
                'description': data.description or "Created by LifeOS AI",
                'start': {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz},
                'end': {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz},
                'colorId': self.COLOR_MAP.get(data.color_category.lower(), "9")
            }

            self.service.events().insert(calendarId='primary', body=event_body).execute()
            return f"✅ Создано: {data.summary} ({start_dt.format('HH:mm')}, {data.duration_minutes} мин)"
        except Exception as e:
            return f"Error create: {e}"

    def update_event(self, args: dict):
        """
        Умное обновление:
        1. Получает текущее событие из Google.
        2. Если меняется duration, но не меняется start -> берет старый start и считает новый end.
        """
        try:
            data = UpdateEventSchema(**args)
            
            # 1. Получаем текущее состояние события
            current_event = self.service.events().get(
                calendarId='primary', 
                eventId=data.event_id
            ).execute()

            if not current_event:
                return "❌ Ошибка: Событие с таким ID не найдено."

            event_body = {}
            if data.summary:
                event_body['summary'] = data.summary

            # --- ЛОГИКА ПЕРЕСЧЕТА ВРЕМЕНИ ---
            should_update_time = False
            
            # Определяем Start Time
            if data.start_time:
                start_dt = pendulum.parse(data.start_time, tz=self.user_tz)
                should_update_time = True
            else:
                # Берем старое время начала
                old_start_str = current_event['start'].get('dateTime')
                if not old_start_str: return "Нельзя менять длительность событий на весь день."
                start_dt = pendulum.parse(old_start_str).in_timezone(self.user_tz)

            # Определяем Duration и End Time
            if data.duration_minutes:
                # Если задана новая длительность
                duration = data.duration_minutes
                should_update_time = True
            elif data.start_time:
                # Если меняем только старт, пытаемся сохранить старую длительность
                old_end_str = current_event['end'].get('dateTime')
                old_end_dt = pendulum.parse(old_end_str).in_timezone(self.user_tz)
                # Вычисляем старую длительность
                duration = old_end_dt.diff(start_dt).in_minutes() # Это может быть неточно, если start сместился
                # Лучше взять разницу старых дат:
                old_start_dt = pendulum.parse(current_event['start']['dateTime'])
                duration = old_end_dt.diff(old_start_dt).in_minutes()
            else:
                duration = 0 # Не меняем время

            # Если нужно обновить время
            if should_update_time or data.duration_minutes:
                end_dt = start_dt.add(minutes=duration)
                event_body['start'] = {'dateTime': start_dt.isoformat(), 'timeZone': self.user_tz}
                event_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}

            if not event_body:
                return "⚠️ Нечего обновлять (параметры не переданы)."

            updated_event = self.service.events().patch(
                calendarId='primary', 
                eventId=data.event_id, 
                body=event_body
            ).execute()
            
            return f"✏️ Обновлено: {updated_event.get('summary')} (Время: {start_dt.format('HH:mm')} - {end_dt.format('HH:mm')})"
            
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