import os
import time
from typing import Literal
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from loguru import logger
import pendulum

SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/calendar.events',
    'https://www.googleapis.com/auth/fitness.activity.read',
    'https://www.googleapis.com/auth/fitness.sleep.read',
    'https://www.googleapis.com/auth/fitness.nutrition.write'
]

class HealthQuerySchema(BaseModel):
    metric_type: Literal["steps", "sleep"] = Field(..., description="steps или sleep")
    date: str = Field(..., description="YYYY-MM-DD")

class LogNutritionSchema(BaseModel):
    food_item_name: str = Field(..., description="Название блюда")
    calories: int = Field(..., description="Ккал")
    protein: int = Field(0, description="Белки (г)")
    fat: int = Field(0, description="Жиры (г)")
    carbs: int = Field(0, description="Углеводы (г)")
    meal_type: str = Field("unknown", description="breakfast, lunch, dinner, snack")

class GoogleFitManager:
    def __init__(self):
        # Таймзона важна для корректного отображения времени
        self.user_tz = os.getenv("USER_TIMEZONE")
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
                except:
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
            
            if data.metric_type == "steps":
                day_start = int(target_date.start_of('day').timestamp() * 1000)
                day_end = int(target_date.end_of('day').timestamp() * 1000)
                return self._get_steps_corrected(day_start, day_end)
            
            elif data.metric_type == "sleep":
                # Ищем сон с 12:00 вчера до 23:59 сегодня
                search_start = int(target_date.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                search_end = int(target_date.end_of('day').timestamp() * 1000)
                return self._get_sleep(search_start, search_end, target_date)
                
        except Exception as e:
            return f"Ошибка Health API: {e}"

    def _get_steps_corrected(self, start_ms, end_ms):
        body = {
            "aggregateBy": [{
                "dataTypeName": "com.google.step_count.delta",
                "dataSourceId": "derived:com.google.step_count.delta:com.google.android.gms:estimated_steps"
            }],
            "bucketByTime": {"durationMillis": end_ms - start_ms},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        try:
            response = self.service.users().dataset().aggregate(userId="me", body=body).execute()
            bucket = response.get('bucket', [])
            if not bucket: return "Шагов: 0"
            dataset = bucket[0].get('dataset', [])
            if not dataset or not dataset[0].get('point'): return "Шагов: 0"
            
            steps = dataset[0]['point'][0]['value'][0]['intVal']
            return f"👣 Шагов (Google Fit): {steps}"
        except Exception as e:
            return f"Ошибка получения шагов: {e}"

    def _get_sleep(self, start_ms, end_ms, target_date_obj):
        """
        Анализирует сон детально: время отбоя, подъема и время в постели.
        """
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
            "startTimeMillis": start_ms, "endTimeMillis": end_ms
        }
        try:
            response = self.service.users().dataset().aggregate(userId="me", body=body).execute()
            
            # Собираем все сегменты
            segments = []
            
            # 1: Awake (в постели), 2: Sleep, 4: Light, 5: Deep, 6: REM
            # Для "Времени в постели" нам важны все, кроме, возможно, "Out of bed" (3)
            # Но Google Fit часто ставит 1 (Awake) внутри сна.
            ALL_SLEEP_TYPES = [1, 2, 4, 5, 6]
            REAL_SLEEP_TYPES = [2, 4, 5, 6] # Без бодрствования

            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        val = point['value'][0]['intVal']
                        if val in ALL_SLEEP_TYPES:
                            start_ns = int(point['startTimeNanos'])
                            end_ns = int(point['endTimeNanos'])
                            segments.append({
                                "start": start_ns,
                                "end": end_ns,
                                "type": val
                            })

            if not segments:
                return f"Данных о сне за {target_date_obj.to_date_string()} нет."

            # Сортируем по времени
            segments.sort(key=lambda x: x["start"])

            # Группируем сегменты в "Сессии сна" (разрыв > 2 часов = новая сессия)
            sessions = []
            if segments:
                current_session = [segments[0]]
                for i in range(1, len(segments)):
                    prev_end = current_session[-1]["end"]
                    curr_start = segments[i]["start"]
                    # Разрыв в наносекундах (2 часа = 2 * 60 * 60 * 1e9)
                    if (curr_start - prev_end) > (2 * 60 * 60 * 1000000000):
                        sessions.append(current_session)
                        current_session = []
                    current_session.append(segments[i])
                sessions.append(current_session)

            # Ищем "Главную сессию" (ту, что закончилась сегодня)
            target_session = None
            for sess in sessions:
                # Берем время окончания последнего сегмента сессии
                last_segment_end = sess[-1]["end"]
                end_dt = pendulum.from_timestamp(last_segment_end / 1e9, tz=self.user_tz)
                
                # Если сессия закончилась в целевой день (или чуть раньше утром)
                if end_dt.is_same_day(target_date_obj):
                    # Если найдено несколько (например, дневной сон), берем самую длинную
                    if target_session is None or (sess[-1]["end"] - sess[0]["start"]) > (target_session[-1]["end"] - target_session[0]["start"]):
                        target_session = sess

            if not target_session:
                 return f"Сон за {target_date_obj.format('DD.MM')} не найден (возможно, еще не синхронизировался)."

            # --- РАСЧЕТЫ ПО СЕССИИ ---
            session_start_ns = target_session[0]["start"]
            session_end_ns = target_session[-1]["end"]
            
            # Время в постели
            bed_start_dt = pendulum.from_timestamp(session_start_ns / 1e9, tz=self.user_tz)
            bed_end_dt = pendulum.from_timestamp(session_end_ns / 1e9, tz=self.user_tz)
            
            time_in_bed_min = (session_end_ns - session_start_ns) / 1e9 / 60
            
            # Реальный сон (сумма фаз)
            real_sleep_min = 0
            for seg in target_session:
                if seg["type"] in REAL_SLEEP_TYPES:
                    real_sleep_min += (seg["end"] - seg["start"]) / 1e9 / 60
            
            # Форматирование
            bed_h = int(time_in_bed_min // 60)
            bed_m = int(time_in_bed_min % 60)
            
            real_h = int(real_sleep_min // 60)
            real_m = int(real_sleep_min % 60)

            return (
                f"🛏 <b>Сон за {target_date_obj.format('DD.MM')}:</b>\n"
                f"• Лег: {bed_start_dt.format('HH:mm')}\n"
                f"• Встал: {bed_end_dt.format('HH:mm')}\n"
                f"• <b>В постели:</b> {bed_h} ч {bed_m} мин\n"
                f"• <b>Чистый сон:</b> {real_h} ч {real_m} мин"
            )
            
        except Exception as e:
            return f"Ошибка обработки сна: {e}"

    # ... (Ниже код для log_nutrition без изменений) ...
    def _get_or_create_nutrition_datasource(self):
        try:
            data_sources = self.service.users().dataSources().list(userId="me", dataTypeName="com.google.nutrition").execute()
            for ds in data_sources.get("dataSource", []):
                if "LifeOS_Nutrition_v2" in ds.get("dataStreamName", ""):
                    return ds["dataStreamId"]
        except Exception:
            pass
        body = {
            "dataStreamName": "LifeOS_Nutrition_v2", "type": "raw", "application": {"name": "LifeOS Agent", "version": "1"},
            "dataType": {"name": "com.google.nutrition", "field": [{"name": "nutrients", "format": "map"}, {"name": "meal_type", "format": "integer"}, {"name": "food_item", "format": "string"}]},
            "device": {"manufacturer": "LifeOS", "model": "Agent", "type": "unknown", "uid": "lifeos_agent_device_v2", "version": "1"}
        }
        try:
            created_ds = self.service.users().dataSources().create(userId="me", body=body).execute()
            return created_ds['dataStreamId']
        except Exception as e:
            raise e

    def log_nutrition(self, args: dict):
        try:
            data = LogNutritionSchema(**args)
            datasource_id = self._get_or_create_nutrition_datasource()
            now_ns = time.time_ns()
            end_ns = now_ns + 1000000000 
            dataset_id = f"{now_ns}-{end_ns}"
            nutrients = {"calories": float(data.calories), "protein": float(data.protein), "fat.total": float(data.fat), "carbs.total": float(data.carbs)}
            meal_map = {"breakfast": 2, "lunch": 3, "dinner": 4, "snack": 5}
            meal_val = meal_map.get(data.meal_type, 5)
            point = {"dataTypeName": "com.google.nutrition", "startTimeNanos": now_ns, "endTimeNanos": end_ns, "value": [{"mapVal": [{"key": k, "value": {"fpVal": v}} for k, v in nutrients.items()]}, {"intVal": meal_val}, {"strVal": data.food_item_name}]}
            dataset_payload = {"dataSourceId": datasource_id, "minStartTimeNs": now_ns, "maxEndTimeNs": end_ns, "point": [point]}
            self.service.users().dataSources().datasets().patch(userId="me", dataSourceId=datasource_id, datasetId=dataset_id, body=dataset_payload).execute()
            return f"✅ <b>Записано в Google Fit:</b> {data.food_item_name} ({data.calories} ккал)"
        except Exception as e:
            logger.error(f"Fit Write Error: {e}")
            return f"Ошибка записи еды: {e}"

def get_health_data_tool(args): return GoogleFitManager().get_data(args)
def log_nutrition_tool(args): return GoogleFitManager().log_nutrition(args)