import os
import json
from typing import Optional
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

# --- Схемы данных ---
class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Краткое название задачи (с большой буквы)")
    description: Optional[str] = Field(None, description="Доп. детали. Оставь пустым, если не указано.")
    start_time: str = Field(..., description="ISO формат времени начала (YYYY-MM-DDTHH:MM:SS)")
    duration_minutes: int = Field(..., description="Длительность в минутах")
    # Обновленный список категорий
    color_category: str = Field(..., description="Категория: home, english, morning, commute, college, rest, sleep, work")

class GetEventsSchema(BaseModel):
    # Изменяем схему: теперь запрашиваем диапазон
    start_date: str = Field(..., description="Дата начала проверки (YYYY-MM-DD)")
    days: int = Field(default=3, description="На сколько дней вперед проверить расписание")

class GoogleCalendarManager:
    def __init__(self):
        self.creds = self._authenticate()
        self.service = build('calendar', 'v3', credentials=self.creds)
        
        # --- ТВОИ НОВЫЕ ЦВЕТА (Google Calendar Color IDs) ---
        self.COLOR_MAP = {
            "sleep": "1",       # 🟣 Лаванда (Sleep)
            "rest": "2",        # 🟢 Шалфей (Rest)
            "english": "3",     # 🍇 Виноград (English)
            "morning": "5",     # 🍌 Банан (Wake up)
            "commute": "8",     # ⚫ Графит (Road)
            "college": "9",     # 🔵 Черника (College/Default)
            "home": "11",       # 🔴 Фламинго (Chores)
            "work": "9",        # 🔵 Черника (Work - пусть будет как колледж или выбери другой)
            "health": "10"       # 🟢 Шалфей (Sport - как отдых или можно 10 - Базилик)
        }

    def _authenticate(self):
        creds = None
        if os.path.exists('token.json'):
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception:
                    if os.path.exists('token.json'): os.remove('token.json')
                    return self._authenticate()
            else:
                flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)
                creds = flow.run_local_server(port=0)
            with open('token.json', 'w') as token:
                token.write(creds.to_json())
        return creds

    def list_events(self, start_date_str: str, days: int = 3) -> str:
        """Получает расписание на несколько дней сразу."""
        try:
            user_tz = os.getenv("USER_TIMEZONE", "UTC")
            start_date = pendulum.parse(start_date_str, tz=user_tz).start_of('day')
            end_date = start_date.add(days=days).end_of('day')
            
            time_min = start_date.isoformat()
            time_max = end_date.isoformat()

            events_result = self.service.events().list(
                calendarId='primary', timeMin=time_min, timeMax=time_max,
                singleEvents=True, orderBy='startTime'
            ).execute()
            
            events = events_result.get('items', [])
            if not events: return f"С {start_date_str} на {days} дн. календарь полностью свободен."

            report = f"Твое расписание с {start_date_str} на {days} дня(ей):\n"
            # Группируем события по дням для лучшего понимания моделью
            current_day = ""
            for event in events:
                start = event['start'].get('dateTime', event['start'].get('date'))
                dt = pendulum.parse(start, tz=user_tz)
                day_str = dt.format("YYYY-MM-DD (dddd)")
                
                if day_str != current_day:
                    report += f"\n--- {day_str} ---\n"
                    current_day = day_str
                
                time_str = dt.format("HH:mm") if 'dateTime' in event['start'] else "Весь день"
                report += f"- {time_str}: {event['summary']}\n"
            
            return report
        except Exception as e:
            return f"Ошибка чтения: {e}"

    def create_event(self, args: dict):
        """Создание события"""
        try:
            user_tz = os.getenv("USER_TIMEZONE", "UTC")
            data = CalendarEventSchema(**args)
            
            # Фикс регистра (первая буква заглавная)
            if data.summary:
                data.summary = data.summary[0].upper() + data.summary[1:]

            start_dt = pendulum.parse(data.start_time, tz=user_tz)
            end_dt = start_dt.add(minutes=data.duration_minutes)
            color_id = self.COLOR_MAP.get(data.color_category.lower(), "9") # 9 по дефолту

            event_body = {
                'summary': data.summary,
                'description': data.description,
                'start': {'dateTime': start_dt.isoformat(), 'timeZone': user_tz},
                'end': {'dateTime': end_dt.isoformat(), 'timeZone': user_tz},
                'colorId': color_id,
                'reminders': {'useDefault': False, 'overrides': [{'method': 'popup', 'minutes': 10}]}
            }

            event = self.service.events().insert(calendarId='primary', body=event_body).execute()
            return {"status": "success", "link": event.get('htmlLink')}

        except Exception as e:
            logger.error(f"Calendar Error: {e}")
            return {"status": "error", "message": str(e)}

# --- WRAPPER FUNCTIONS (ИХ НЕ БЫЛО И ИЗ-ЗА ЭТОГО БЫЛА ОШИБКА) ---
def create_calendar_event_tool(args):
    return GoogleCalendarManager().create_event(args)

def list_calendar_events_tool(args):
    return GoogleCalendarManager().list_events(
        args.get('start_date'), 
        args.get('days', 3)
    )