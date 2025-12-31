import os
import pendulum
from typing import Literal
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

class HealthQuerySchema(BaseModel):
    metric_type: Literal["steps", "sleep"] = Field(..., description="Тип данных: 'steps' (шаги) или 'sleep' (сон)")
    date: str = Field(..., description="Дата в формате YYYY-MM-DD")

class GoogleFitManager:
    def __init__(self):
        # Чтобы не зависеть от порядка импортов, читаем таймзону прямо при инициализации
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Moscow")
        self.creds = self._authenticate()
        self.service = build('fitness', 'v1', credentials=self.creds)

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

    def get_data(self, args: dict):
        try:
            data = HealthQuerySchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            
            # Для шагов: строго текущий день
            day_start = int(target_date.start_of('day').timestamp() * 1000)
            day_end = int(target_date.end_of('day').timestamp() * 1000)

            if data.metric_type == "steps":
                return self._get_steps(day_start, day_end)
            
            elif data.metric_type == "sleep":
                # Окно сна: с 12:00 вчера до 12:00 сегодня
                sleep_start = int(target_date.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                sleep_end = int(target_date.at(12, 0, 0).timestamp() * 1000)
                return self._get_sleep(sleep_start, sleep_end)
                
        except Exception as e:
            logger.error(f"Health API Error: {e}")
            return {"status": "error", "message": str(e)}

    def _get_steps(self, start_ms, end_ms):
        """Агрегация шагов"""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.step_count.delta"}],
            "bucketByTime": {"durationMillis": end_ms - start_ms},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        try:
            response = self.service.users().dataset().aggregate(userId="me", body=body).execute()
            bucket = response.get('bucket', [])[0]
            point = bucket.get('dataset', [])[0].get('point')
            if not point:
                return "Данных о шагах нет (0 шагов)."
            
            steps = point[0]['value'][0]['intVal']
            return f"Шагов пройдено: {steps}"
        except Exception:
            return "0 шагов"

    def _get_sleep(self, start_ms, end_ms):
        """
        Умная проверка сна с определением времени начала и конца.
        """
        # 1. Пробуем Sleep Segment (современный формат)
        result = self._query_aggregate(start_ms, end_ms, "com.google.sleep.segment")
        if result['minutes'] > 0:
            return self._format_sleep(result, "Sleep Segment")

        # 2. Если пусто — пробуем Activity Segment (устаревший формат)
        result = self._query_aggregate(start_ms, end_ms, "com.google.activity.segment", filter_activity=72)
        if result['minutes'] > 0:
            return self._format_sleep(result, "Activity Segment")

        return "Данных о сне не найдено (проверьте синхронизацию Google Fit)."

    def _query_aggregate(self, start_ms, end_ms, data_type_name, filter_activity=None):
        """Возвращает словарь {minutes, start_ts, end_ts}"""
        body = {
            "aggregateBy": [{"dataTypeName": data_type_name}],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        
        total_minutes = 0.0
        min_start = float('inf')
        max_end = 0
        
        try:
            response = self.service.users().dataset().aggregate(userId="me", body=body).execute()
            
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        # Фильтр активности (если нужен)
                        if filter_activity is not None:
                            val = point['value'][0]['intVal']
                            if val != filter_activity:
                                continue
                        
                        start_nano = int(point['startTimeNanos'])
                        end_nano = int(point['endTimeNanos'])
                        
                        # Обновляем границы сна
                        # Переводим в миллисекунды для сравнения
                        start_millis = start_nano / 1_000_000
                        end_millis = end_nano / 1_000_000
                        
                        if start_millis < min_start: min_start = start_millis
                        if end_millis > max_end: max_end = end_millis
                        
                        duration_mins = (end_nano - start_nano) / 1_000_000 / 1000 / 60
                        total_minutes += duration_mins
            
            return {
                "minutes": total_minutes,
                "start_ts": min_start if total_minutes > 0 else None,
                "end_ts": max_end if total_minutes > 0 else None
            }
        except Exception as e:
            logger.warning(f"Error querying {data_type_name}: {e}")
            return {"minutes": 0, "start_ts": None, "end_ts": None}

    def _format_sleep(self, data: dict, source: str):
        total_minutes = data['minutes']
        start_ts = data['start_ts']
        end_ts = data['end_ts']
        
        hours = int(total_minutes // 60)
        mins = int(total_minutes % 60)
        
        # Форматируем время начала и конца
        try:
            start_dt = pendulum.from_timestamp(start_ts / 1000, tz=self.user_tz)
            end_dt = pendulum.from_timestamp(end_ts / 1000, tz=self.user_tz)
            time_str = f"с {start_dt.format('HH:mm')} до {end_dt.format('HH:mm')}"
        except Exception:
            time_str = "(время не определено)"

        return f"Сон: {time_str}. Всего: {hours} ч {mins} мин."

def get_health_data_tool(args):
    manager = GoogleFitManager()
    return manager.get_data(args)