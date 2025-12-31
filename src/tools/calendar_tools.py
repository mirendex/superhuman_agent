import os
from typing import Optional, List
import pendulum
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger

SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/fitness.activity.read',
    'https://www.googleapis.com/auth/fitness.sleep.read'
]

# --- ИСПРАВЛЕННЫЕ СХЕМЫ ---
class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Название задачи")
    description: Optional[str] = Field(None, description="Детали задачи")
    start_time: str = Field(..., description="Время начала (ISO: YYYY-MM-DDTHH:MM:SS)")
    duration_minutes: int = Field(..., description="Длительность (минуты)")
    color_category: str = Field("college", description="Категория: home, english, morning, commute, college, rest, sleep, work")

class GetEventsSchema(BaseModel):
    # ПЕРЕИМЕНОВАЛИ start_date -> date, чтобы совпадало с вызовом в агенте
    date: str = Field(..., description="Дата проверки (YYYY-MM-DD)")
    days: int = Field(default=3, description="Сколько дней проверить")

class GoogleCalendarManager:
    def __init__(self):
        self.creds = self._authenticate()
        self.service = build('calendar', 'v3', credentials=self.creds)
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Moscow") # Дефолтная таймзона
        
        self.COLOR_MAP = {
            "sleep": "1", "rest": "2", "english": "3", 
            "morning": "5", "commute": "8", "college": "9", 
            "work": "9", "home": "11", "health": "10"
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

    def list_events(self, date_str: str, days: int = 3) -> str:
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
                return f"🗓 Календарь свободен с {date_str} на {days} дн."

            report = f"📅 ЗАНЯТОСТЬ ({date_str} + {days} дн):\n"
            current_day = ""
            for event in events:
                start = event['start'].get('dateTime', event['start'].get('date'))
                dt = pendulum.parse(start).in_timezone(self.user_tz)
                day_str = dt.format("DD.MM (dddd)")
                
                if day_str != current_day:
                    report += f"\n--- {day_str} ---\n"
                    current_day = day_str
                
                # Если событие на весь день
                if 'date' in event['start']:
                    report += f"[Весь день] {event['summary']}\n"
                else:
                    end = event['end'].get('dateTime')
                    end_dt = pendulum.parse(end).in_timezone(self.user_tz)
                    report += f"{dt.format('HH:mm')} - {end_dt.format('HH:mm')} | {event['summary']}\n"
            
            return report
        except Exception as e:
            return f"Error listing events: {e}"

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

            event = self.service.events().insert(calendarId='primary', body=event_body).execute()
            return {"status": "success", "msg": f"Создано: {data.summary} в {start_dt.format('HH:mm')}", "link": event.get('htmlLink')}
        except Exception as e:
            return {"status": "error", "message": str(e)}

# Wrappers
def create_calendar_event_tool(args):
    return GoogleCalendarManager().create_event(args)

def list_calendar_events_tool(args):
    return GoogleCalendarManager().list_events(args.get('date'), args.get('days', 3))