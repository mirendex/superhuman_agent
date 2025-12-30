import os
import json
import pendulum
from typing import Literal
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger

# Добавляем новые права доступа (Scopes)
# ВАЖНО: Мы запрашиваем доступ к ФИЗИЧЕСКОЙ АКТИВНОСТИ и СНУ
SCOPES = [
    'https://www.googleapis.com/auth/calendar',  # Старый скоуп
    'https://www.googleapis.com/auth/fitness.activity.read', # Шаги, спорт
    'https://www.googleapis.com/auth/fitness.sleep.read'     # Сон
]

class HealthQuerySchema(BaseModel):
    """Запрос данных о здоровье."""
    metric_type: Literal["steps", "sleep"] = Field(..., description="Тип данных: 'steps' (шаги) или 'sleep' (сон)")
    date: str = Field(..., description="Дата в формате YYYY-MM-DD")

class GoogleFitManager:
    def __init__(self):
        self.creds = self._authenticate()
        self.service = build('fitness', 'v1', credentials=self.creds)

    def _authenticate(self):
        """Тот же метод аутентификации, но с обновленными SCOPES"""
        creds = None
        if os.path.exists('token.json'):
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        
        # Если токена нет или у него изменились SCOPES (а они изменились!), 
        # нам нужно перелогиниться.
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception:
                    # Если обновить нельзя (например, новые скоупы), удаляем и заново
                    if os.path.exists('token.json'):
                        os.remove('token.json')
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
            target_date = pendulum.parse(data.date)
            
            # Начало и конец дня в миллисекундах (Unix Epoch)
            start_time = int(target_date.start_of('day').timestamp() * 1000)
            end_time = int(target_date.end_of('day').timestamp() * 1000)

            if data.metric_type == "steps":
                return self._get_steps(start_time, end_time)
            elif data.metric_type == "sleep":
                return self._get_sleep(start_time, end_time)
                
        except Exception as e:
            logger.error(f"Health API Error: {e}")
            return {"status": "error", "message": str(e)}

    def _get_steps(self, start_ms, end_ms):
        """Агрегация шагов (com.google.step_count.delta)"""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.step_count.delta"}],
            "bucketByTime": {"durationMillis": end_ms - start_ms}, # Весь день одним куском
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        response = self.service.users().dataset().aggregate(userId="me", body=body).execute()
        
        try:
            bucket = response['bucket'][0]
            if not bucket['dataset'][0]['point']:
                return {"status": "success", "steps": 0, "message": "Данных о шагах нет"}
            
            steps = bucket['dataset'][0]['point'][0]['value'][0]['intVal']
            return {"status": "success", "steps": steps, "message": f"Шагов пройдено: {steps}"}
        except (KeyError, IndexError):
            return {"status": "success", "steps": 0, "message": "0 шагов"}

    def _get_sleep(self, start_ms, end_ms):
        """Агрегация сна (com.google.sleep.segment)"""
        # Для сна лучше брать диапазон пошире, так как сессия может начаться вчера
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        # Запрашиваем сессии
        response = self.service.users().sessions().list(userId="me", activityType=72, startTime=os.getenv("START_ISO", None)).execute() 
        # Activity Type 72 = Sleep
        
        # Упрощенная логика: берем сессии сессии сна, которые попали в этот день
        # (Более сложная логика требует анализа сегментов внутри сессий)
        
        # В рамках MVP используем aggregate bucket по activity type
        body = {
            "aggregateBy": [{
                "dataTypeName": "com.google.sleep.segment",
            }],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        # Google Fit REST API для сна сложен, часто данные лежат в Sessions, а не в Dataset.
        # Попробуем достать сессии напрямую.
        
        sessions_response = self.service.users().sessions().list(
            userId="me", 
            startTime=pendulum.from_timestamp(start_ms/1000).to_iso8601_string(),
            endTime=pendulum.from_timestamp(end_ms/1000).to_iso8601_string(),
            activityType=[72] # 72 = Sleep
        ).execute()

        total_minutes = 0
        for session in sessions_response.get('session', []):
            # Считаем длительность
            duration_ms = int(session['endTimeMillis']) - int(session['startTimeMillis'])
            total_minutes += duration_ms / 1000 / 60
            
        hours = int(total_minutes // 60)
        mins = int(total_minutes % 60)
        
        if total_minutes == 0:
             return {"status": "success", "sleep_minutes": 0, "message": "Данных о сне не найдено (убедитесь, что синхронизация включена)"}

        return {
            "status": "success", 
            "sleep_minutes": total_minutes, 
            "message": f"Сон составил: {hours} ч {mins} мин"
        }

def get_health_data_tool(args):
    manager = GoogleFitManager()
    return manager.get_data(args)