import os
import time
import json
import asyncio
import pendulum
from typing import Literal, Optional
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from loguru import logger
from unittest.mock import MagicMock

from src.infrastructure.google_auth import GoogleAuthService

# ==========================================
# МОДЕЛИ ДАННЫХ (SCHEMAS)
# ==========================================

class HealthQuerySchema(BaseModel):
    metric_type: Literal["steps", "sleep", "recovery", "weight", "calories"] = Field(..., description="Тип метрики")
    date: str = Field(..., description="YYYY-MM-DD или 'today'")

class LogNutritionSchema(BaseModel):
    food_item_name: str = Field(..., description="Название блюда")
    calories: int = Field(..., description="Ккал")
    protein: int = Field(0, description="Белки (г)")
    fat: int = Field(0, description="Жиры (г)")
    carbs: int = Field(0, description="Углеводы (г)")
    meal_type: str = Field("unknown", description="breakfast, lunch, dinner, snack")

# ==========================================
# МЕНЕДЖЕР GOOGLE FIT
# ==========================================

class GoogleFitManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(GoogleFitManager, cls).__new__(cls)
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
            
        # Таймзона важна для корректного отображения времени
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        # Если авторизация удалась — строим сервис, если нет — создаем "пустышку" (Mock)
        if self.creds:
            self.service = build('fitness', 'v1', credentials=self.creds)
        else:
            self.service = MagicMock()  # CI/CD режим

    async def _execute_async(self, request):
        """Выполняет синхронный Google API запрос в executor, не блокируя event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    # --- УНИВЕРСАЛЬНЫЙ МЕТОД ПОЛУЧЕНИЯ ДАННЫХ ---

    async def get_data(self, args: dict):
        try:
            data = HealthQuerySchema(**args)
            
            # Обработка 'today'
            if data.date.lower() == 'today':
                target_date = pendulum.now(tz=self.user_tz)
            else:
                target_date = pendulum.parse(data.date, tz=self.user_tz)
            
            day_start = int(target_date.start_of('day').timestamp() * 1000)
            day_end = int(target_date.end_of('day').timestamp() * 1000)

            if data.metric_type == "steps":
                return await self._get_steps_corrected(day_start, day_end)
            
            elif data.metric_type == "sleep":
                # Ищем сон с 12:00 вчера до 23:59 сегодня (чтобы захватить ночь)
                search_start = int(target_date.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                return await self._get_sleep(search_start, day_end, target_date)
            
            elif data.metric_type == "recovery":
                return await self.get_recovery_status()
            
            elif data.metric_type == "weight":
                return await self.get_weight_trend()
            
            elif data.metric_type == "calories":
                return await self.get_calories_expended(day_start, day_end)
                
        except Exception as e:
            return f"Ошибка Health API: {e}"

    # --- 1. RECOVERY & HEART RATE (БИОМЕТРИЯ) ---

    async def get_recovery_status(self) -> str:
        """
        Возвращает пульс покоя (RHR) и математический тренд.
        ВЫВОДЫ о состоянии энергии делает Main loop или LLM, сопоставляя это со сном.
        """
        try:
            now = pendulum.now(tz=self.user_tz)
            
            # 1. Определяем интервал (последние 24 часа)
            end_ms = int(now.timestamp() * 1000)
            start_ms = int(now.subtract(hours=24).timestamp() * 1000)
            
            # 2. Запрашиваем данные
            body = {
                "aggregateBy": [{"dataTypeName": "com.google.heart_rate.bpm"}],
                "bucketByTime": {"durationMillis": 3600000}, 
                "startTimeMillis": start_ms,
                "endTimeMillis": end_ms
            }
            
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            hourly_averages = []
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        if 'fpVal' in point['value'][0]:
                            hourly_averages.append(point['value'][0]['fpVal'])
            
            if not hourly_averages:
                return "Нет данных о пульсе."

            # 3. Находим мин. пульс (RHR)
            resting_hr_today = min(hourly_averages)
            baseline = 65.0 
            
            diff = resting_hr_today - baseline
            
            # Возвращаем нейтральный статус с трендом
            trend_emoji = "➡️"
            trend_text = "в норме"
            
            if diff > 5: 
                trend_emoji = "📈"
                trend_text = f"повышен на {int(diff)}"
            elif diff < -5:
                trend_emoji = "📉"
                trend_text = f"ниже нормы на {int(abs(diff))}"
                
            return f"Пульс покоя: {int(resting_hr_today)} ({trend_emoji} {trend_text})"
                
        except Exception as e:
            return f"Ошибка анализа RHR: {e}"

    async def _get_avg_heart_rate(self, start_ms, end_ms):
        """Вспомогательный метод для получения среднего пульса."""
        body = {
            "aggregateBy": [{
                "dataTypeName": "com.google.heart_rate.bpm",
                # Пытаемся взять смерженные данные
                "dataSourceId": "derived:com.google.heart_rate.bpm:com.google.android.gms:merge_heart_rate_bpm"
            }],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        try:
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            bucket = response.get('bucket', [])
            if bucket and bucket[0].get('dataset'):
                points = bucket[0]['dataset'][0].get('point', [])
                if points:
                    # com.google.heart_rate.summary обычно возвращает [avg, max, min]
                    # Но здесь мы запрашиваем bpm напрямую. Aggregate может вернуть avg.
                    return points[0]['value'][0]['fpVal']
        except Exception:
            # Fallback: пробуем без dataSourceId, просто по типу
            try:
                body_fallback = {
                    "aggregateBy": [{"dataTypeName": "com.google.heart_rate.bpm"}],
                    "startTimeMillis": start_ms,
                    "endTimeMillis": end_ms
                }
                request = self.service.users().dataset().aggregate(userId="me", body=body_fallback)
                response = await self._execute_async(request)
                bucket = response.get('bucket', [])
                if bucket and bucket[0].get('dataset'):
                    points = bucket[0]['dataset'][0].get('point', [])
                    if points:
                        return points[0]['value'][0]['fpVal']
            except:
                pass
        return None

    # --- 2. WEIGHT TRACKING (ВЕС) ---

    async def get_weight_trend(self) -> str:
        """Получает последний вес и изменение за 30 дней."""
        try:
            now = pendulum.now(tz=self.user_tz)
            start_ms = int(now.subtract(days=30).timestamp() * 1000)
            end_ms = int(now.timestamp() * 1000)
            
            body = {
                "aggregateBy": [{"dataTypeName": "com.google.weight"}],
                "startTimeMillis": start_ms, "endTimeMillis": end_ms
            }
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            points = []
            for b in response.get('bucket', []):
                for ds in b.get('dataset', []):
                    for p in ds.get('point', []):
                        if 'fpVal' in p['value'][0]:
                            points.append(p['value'][0]['fpVal'])
            
            if not points: return "Нет данных о весе за 30 дней."
            
            current = points[-1]
            start = points[0]
            diff = current - start
            return f"⚖️ Вес: {current:.1f} кг (Изменение за 30 дней: {diff:+.1f} кг)"
        except Exception as e:
            return f"Weight Error: {e}"

    # --- 3. CALORIES (АКТИВНЫЕ) ---

    async def get_calories_expended(self, start_ms, end_ms) -> str:
        """Возвращает потраченные калории."""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.calories.expended"}],
            "startTimeMillis": start_ms, "endTimeMillis": end_ms
        }
        try:
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            total_cal = 0.0
            for b in response.get('bucket', []):
                for ds in b.get('dataset', []):
                    for p in ds.get('point', []):
                        total_cal += p['value'][0]['fpVal']
            return f"{int(total_cal)}"
        except Exception:
            return "0"

    # --- 4. AGGREGATION METHODS (STEPS & SLEEP) ---

    async def get_avg_steps(self, days: int = 7) -> str:
        """Считает среднее количество шагов за последние N дней."""
        try:
            end_dt = pendulum.now(tz=self.user_tz).end_of('day')
            start_dt = end_dt.subtract(days=days).start_of('day')
            
            start_ms = int(start_dt.timestamp() * 1000)
            end_ms = int(end_dt.timestamp() * 1000)
            
            body = {
                "aggregateBy": [{
                    "dataTypeName": "com.google.step_count.delta",
                    # merge_step_deltas для точных данных
                    "dataSourceId": "derived:com.google.step_count.delta:com.google.android.gms:merge_step_deltas"
                }],
                "bucketByTime": {"durationMillis": 86400000}, # Разбивка по дням (24ч)
                "startTimeMillis": start_ms,
                "endTimeMillis": end_ms
            }
            
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            total_steps = 0
            valid_days = 0
            
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        if 'value' in point:
                            val = point['value'][0]['intVal']
                            if val > 0:
                                total_steps += val
                                valid_days += 1
            
            if valid_days == 0: return "0 (нет данных)"
            avg = int(total_steps / valid_days)
            return f"{avg} шагов/день"
            
        except Exception as e:
            logger.error(f"Avg Steps Error: {e}")
            return "Ошибка данных шагов"

    async def get_avg_sleep(self, days: int = 7) -> str:
        """Считает честное среднее время чистого сна за N дней."""
        try:
            total_minutes = 0
            valid_days = 0
            
            for i in range(1, days + 1):
                date_cursor = pendulum.now(self.user_tz).subtract(days=i)
                
                # Ищем сон с 12:00 (предыдущего дня) до 23:59 (целевого дня)
                start_search = int(date_cursor.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                end_search = int(date_cursor.end_of('day').timestamp() * 1000)
                
                body = {
                    "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
                    "startTimeMillis": start_search, "endTimeMillis": end_search
                }
                
                try:
                    request = self.service.users().dataset().aggregate(userId="me", body=body)
                    response = await self._execute_async(request)
                    bucket = response.get('bucket', [])
                    
                    daily_sleep_min = 0
                    has_data = False
                    
                    # Типы сна: 2 (Sleep), 4 (Light), 5 (Deep), 6 (REM)
                    REAL_SLEEP_TYPES = [2, 4, 5, 6]
                    
                    for b in bucket:
                        for ds in b.get('dataset', []):
                            for p in ds.get('point', []):
                                sleep_type = p['value'][0]['intVal']
                                start_t = int(p['startTimeNanos'])
                                end_t = int(p['endTimeNanos'])
                                
                                if sleep_type in REAL_SLEEP_TYPES:
                                    duration_min = (end_t - start_t) / 1e9 / 60
                                    daily_sleep_min += duration_min
                                    has_data = True
                    
                    if has_data and daily_sleep_min > 180:
                        total_minutes += daily_sleep_min
                        valid_days += 1
                        
                except Exception:
                    continue

            if valid_days == 0:
                return "Нет данных о сне за неделю."
            
            avg_min = int(total_minutes / valid_days)
            hours = avg_min // 60
            minutes = avg_min % 60
            
            return f"{hours}ч {minutes}мин (в среднем за {valid_days} дн.)"

        except Exception as e:
            logger.error(f"Avg Sleep Error: {e}")
            return "Ошибка расчета сна"

    async def get_last_night_sleep(self) -> str:
        """Получает данные о сне прошлой ночью (для вечернего отчёта)."""
        try:
            now = pendulum.now(tz=self.user_tz)
            
            # Ищем сон с 18:00 вчера до 14:00 сегодня (покрывает ночной сон)
            start_search = int(now.subtract(days=1).at(18, 0, 0).timestamp() * 1000)
            end_search = int(now.at(14, 0, 0).timestamp() * 1000)
            
            body = {
                "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
                "startTimeMillis": start_search,
                "endTimeMillis": end_search
            }
            
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            total_sleep_min = 0
            deep_sleep_min = 0
            rem_sleep_min = 0
            light_sleep_min = 0
            
            # Типы сна: 2 (Sleep/Generic), 4 (Light), 5 (Deep), 6 (REM)
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        sleep_type = point['value'][0]['intVal']
                        start_t = int(point['startTimeNanos'])
                        end_t = int(point['endTimeNanos'])
                        duration_min = (end_t - start_t) / 1e9 / 60
                        
                        if sleep_type == 5:  # Deep
                            deep_sleep_min += duration_min
                            total_sleep_min += duration_min
                        elif sleep_type == 6:  # REM
                            rem_sleep_min += duration_min
                            total_sleep_min += duration_min
                        elif sleep_type == 4:  # Light
                            light_sleep_min += duration_min
                            total_sleep_min += duration_min
                        elif sleep_type == 2:  # Generic sleep
                            total_sleep_min += duration_min
            
            if total_sleep_min < 60:  # Меньше часа — считаем что нет данных
                return "😴 Нет данных о сне прошлой ночью"
            
            hours = int(total_sleep_min // 60)
            minutes = int(total_sleep_min % 60)
            
            # Формируем детальный отчёт если есть фазы
            if deep_sleep_min > 0 or rem_sleep_min > 0:
                deep_h = int(deep_sleep_min // 60)
                deep_m = int(deep_sleep_min % 60)
                rem_h = int(rem_sleep_min // 60)
                rem_m = int(rem_sleep_min % 60)
                
                quality = "😊 Хорошо" if deep_sleep_min >= 60 else "😐 Мало глубокого сна"
                
                return (
                    f"😴 {hours}ч {minutes}мин "
                    f"(Глубокий: {deep_h}ч{deep_m}м, REM: {rem_h}ч{rem_m}м) — {quality}"
                )
            else:
                return f"😴 {hours}ч {minutes}мин"
                
        except Exception as e:
            logger.error(f"Last Night Sleep Error: {e}")
            return "Ошибка получения данных о сне"

    # --- INTERNAL HELPERS ---

    async def _get_steps_corrected(self, start_ms, end_ms):
        """
        Получает шаги из Samsung Health или часов Galaxy Watch.
        
        Google Fit API суммирует данные со всех источников (телефон + часы),
        что приводит к двойному подсчёту. Поэтому запрашиваем данные 
        из конкретного источника — Samsung Health (приоритет) или часов.
        """
        # Источники в порядке приоритета (Samsung Health → часы → fallback)
        priority_sources = [
            # Samsung Health app (shealth) - основной источник
            "com.sec.android.app.shealth",
            # Galaxy Watch напрямую
            "samsung:SM-R",
            # Другие wearables
            "wear",
        ]
        
        try:
            # Получаем список всех источников шагов
            request = self.service.users().dataSources().list(
                userId="me",
                dataTypeName="com.google.step_count.delta"
            )
            sources_response = await self._execute_async(request)
            
            data_sources = sources_response.get('dataSource', [])
            
            # Ищем источник по приоритету
            for priority_keyword in priority_sources:
                for ds in data_sources:
                    ds_id = ds.get('dataStreamId', '')
                    
                    if priority_keyword.lower() in ds_id.lower():
                        try:
                            body = {
                                "aggregateBy": [{
                                    "dataTypeName": "com.google.step_count.delta",
                                    "dataSourceId": ds_id
                                }],
                                "bucketByTime": {"durationMillis": end_ms - start_ms},
                                "startTimeMillis": start_ms,
                                "endTimeMillis": end_ms
                            }
                            request = self.service.users().dataset().aggregate(userId="me", body=body)
                            response = await self._execute_async(request)
                            bucket = response.get('bucket', [])
                            if bucket:
                                dataset = bucket[0].get('dataset', [])
                                if dataset and dataset[0].get('point'):
                                    steps = dataset[0]['point'][0]['value'][0]['intVal']
                                    if steps > 0:
                                        return f"👣 Шагов: {steps}"
                        except:
                            continue
            
            # Если ничего не нашли — fallback на merge_step_deltas
            return await self._get_steps_fallback(start_ms, end_ms)
            
        except Exception as e:
            return await self._get_steps_fallback(start_ms, end_ms)
    
    async def _get_steps_fallback(self, start_ms, end_ms):
        """Fallback на merge_step_deltas если Samsung Health недоступен."""
        body = {
            "aggregateBy": [{
                "dataTypeName": "com.google.step_count.delta",
                "dataSourceId": "derived:com.google.step_count.delta:com.google.android.gms:merge_step_deltas"
            }],
            "bucketByTime": {"durationMillis": end_ms - start_ms},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms
        }
        try:
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            bucket = response.get('bucket', [])
            if not bucket: return "Шагов: 0"
            dataset = bucket[0].get('dataset', [])
            if not dataset or not dataset[0].get('point'): return "Шагов: 0"
            
            steps = dataset[0]['point'][0]['value'][0]['intVal']
            return f"👣 Шагов: {steps}"
        except Exception as e:
            return f"Ошибка получения шагов: {e}"

    async def _get_sleep(self, start_ms, end_ms, target_date_obj):
        """
        Анализирует сон детально: время отбоя, подъема и чистое время.
        """
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
            "startTimeMillis": start_ms, "endTimeMillis": end_ms
        }
        try:
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            # 1: Awake (в постели), 2: Sleep, 4: Light, 5: Deep, 6: REM
            ALL_SLEEP_TYPES = [1, 2, 4, 5, 6]
            REAL_SLEEP_TYPES = [2, 4, 5, 6] 

            segments = []
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        val = point['value'][0]['intVal']
                        if val in ALL_SLEEP_TYPES:
                            segments.append({
                                "start": int(point['startTimeNanos']),
                                "end": int(point['endTimeNanos']),
                                "type": val
                            })

            if not segments:
                return f"Данных о сне за {target_date_obj.to_date_string()} нет."

            segments.sort(key=lambda x: x["start"])

            # Группируем сегменты в сессии (разрыв > 2 часов = новая сессия)
            sessions = []
            if segments:
                current_session = [segments[0]]
                for i in range(1, len(segments)):
                    prev_end = current_session[-1]["end"]
                    curr_start = segments[i]["start"]
                    if (curr_start - prev_end) > (2 * 3600 * 1e9):
                        sessions.append(current_session)
                        current_session = []
                    current_session.append(segments[i])
                sessions.append(current_session)

            # Ищем сессию, которая закончилась сегодня утром (или в течение целевого дня)
            target_session = None
            for sess in sessions:
                last_segment_end = sess[-1]["end"]
                end_dt = pendulum.from_timestamp(last_segment_end / 1e9, tz=self.user_tz)
                
                if end_dt.is_same_day(target_date_obj):
                    if target_session is None:
                        target_session = sess
                    else:
                        dur_curr = sess[-1]["end"] - sess[0]["start"]
                        dur_best = target_session[-1]["end"] - target_session[0]["start"]
                        if dur_curr > dur_best:
                            target_session = sess

            if not target_session:
                 return f"Сон за {target_date_obj.format('DD.MM')} не найден."

            # Расчеты
            session_start_ns = target_session[0]["start"]
            session_end_ns = target_session[-1]["end"]
            
            bed_start_dt = pendulum.from_timestamp(session_start_ns / 1e9, tz=self.user_tz)
            bed_end_dt = pendulum.from_timestamp(session_end_ns / 1e9, tz=self.user_tz)
            
            time_in_bed_min = (session_end_ns - session_start_ns) / 1e9 / 60
            
            real_sleep_min = 0
            for seg in target_session:
                if seg["type"] in REAL_SLEEP_TYPES:
                    real_sleep_min += (seg["end"] - seg["start"]) / 1e9 / 60
            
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

    # --- NUTRITION LOGGING (ЕДА) ---

    async def _get_or_create_nutrition_datasource(self):
        try:
            request = self.service.users().dataSources().list(userId="me", dataTypeName="com.google.nutrition")
            data_sources = await self._execute_async(request)
            for ds in data_sources.get("dataSource", []):
                if "LifeOS_Nutrition_v2" in ds.get("dataStreamName", ""):
                    return ds["dataStreamId"]
        except Exception:
            pass
        
        body = {
            "dataStreamName": "LifeOS_Nutrition_v2", 
            "type": "raw", 
            "application": {"name": "LifeOS Agent", "version": "1"},
            "dataType": {
                "name": "com.google.nutrition", 
                "field": [
                    {"name": "nutrients", "format": "map"}, 
                    {"name": "meal_type", "format": "integer"}, 
                    {"name": "food_item", "format": "string"}
                ]
            },
            "device": {"manufacturer": "LifeOS", "model": "Agent", "type": "unknown", "uid": "lifeos_agent_device_v2", "version": "1"}
        }
        try:
            request = self.service.users().dataSources().create(userId="me", body=body)
            created_ds = await self._execute_async(request)
            return created_ds['dataStreamId']
        except Exception as e:
            raise e

    def _detect_meal_type(self) -> str:
        """Автоматически определяет тип приёма пищи по времени суток."""
        now = pendulum.now(tz=self.user_tz)
        hour = now.hour
        
        # Обновленная логика (расширенный обед)
        if 4 <= hour < 12:
            return "breakfast"  # Завтрак: 04:00 - 11:59
        elif 12 <= hour < 17:
            return "lunch"      # Обед: 12:00 - 16:59 (Включает 13:00)
        elif 17 <= hour < 22:
            return "dinner"     # Ужин: 17:00 - 21:59
        elif 22 <= hour or hour < 4:
            return "snack"      # Ночной перекус
        else:
            return "snack"

    async def log_nutrition(self, args: dict):
        try:
            data = LogNutritionSchema(**args)
            datasource_id = await self._get_or_create_nutrition_datasource()
            
            now_ns = time.time_ns()
            end_ns = now_ns + 1000000000 
            dataset_id = f"{now_ns}-{end_ns}"
            
            nutrients = {
                "calories": float(data.calories), 
                "protein": float(data.protein), 
                "fat.total": float(data.fat), 
                "carbs.total": float(data.carbs)
            }
            
            # Автоопределение типа приёма пищи
            meal_type = data.meal_type
            if meal_type == "unknown" or not meal_type:
                meal_type = self._detect_meal_type()
            
            # 1=unknown, 2=breakfast, 3=lunch, 4=dinner, 5=snack
            meal_map = {"breakfast": 2, "lunch": 3, "dinner": 4, "snack": 5}
            meal_val = meal_map.get(meal_type, 5)
            
            # Названия на русском для отображения
            meal_names = {
                "breakfast": "🌅 Завтрак",
                "lunch": "☀️ Обед", 
                "dinner": "🌙 Ужин",
                "snack": "🍎 Перекус"
            }
            meal_display = meal_names.get(meal_type, "🍽 Приём пищи")
            
            point = {
                "dataTypeName": "com.google.nutrition", 
                "startTimeNanos": now_ns, 
                "endTimeNanos": end_ns, 
                "value": [
                    {"mapVal": [{"key": k, "value": {"fpVal": v}} for k, v in nutrients.items()]}, 
                    {"intVal": meal_val}, 
                    {"strVal": data.food_item_name}
                ]
            }
            
            dataset_payload = {
                "dataSourceId": datasource_id, 
                "minStartTimeNs": now_ns, 
                "maxEndTimeNs": end_ns, 
                "point": [point]
            }
            
            request = self.service.users().dataSources().datasets().patch(
                userId="me", dataSourceId=datasource_id, datasetId=dataset_id, body=dataset_payload
            )
            await self._execute_async(request)
            
            # Краткий ответ: КБЖУ и статус
            return (
                f"✅ <b>Записано в Google Fit</b>\n\n"
                f"🍽 <b>{data.food_item_name}</b>\n"
                f"📍 {meal_display} (Авто: {meal_type})\n\n"
                f"📊 <b>КБЖУ:</b>\n"
                f"• 🔥 Калории: <b>{data.calories}</b> ккал\n"
                f"• 🥩 Белки: <b>{data.protein}</b> г\n"
                f"• 🧈 Жиры: <b>{data.fat}</b> г\n"
                f"• 🍞 Углеводы: <b>{data.carbs}</b> г"
            )
        except Exception as e:
            logger.error(f"Fit Write Error: {e}")
            return f"Ошибка записи еды: {e}"

    async def get_today_nutrition_summary(self) -> str:
        """Суммирует нутриенты за сегодня из Google Fit."""
        try:
            now = pendulum.now(tz=self.user_tz)
            start_ms = int(now.start_of('day').timestamp() * 1000)
            end_ms = int(now.end_of('day').timestamp() * 1000)
            
            body = {
                "aggregateBy": [{"dataTypeName": "com.google.nutrition"}],
                "startTimeMillis": start_ms,
                "endTimeMillis": end_ms
            }
            
            request = self.service.users().dataset().aggregate(userId="me", body=body)
            response = await self._execute_async(request)
            
            # Инициализация счётчиков
            total_calories = 0.0
            total_protein = 0.0
            total_fat = 0.0
            total_carbs = 0.0
            meals_count = 0
            
            for bucket in response.get('bucket', []):
                for dataset in bucket.get('dataset', []):
                    for point in dataset.get('point', []):
                        meals_count += 1
                        values = point.get('value', [])
                        
                        # Первый value — это mapVal с нутриентами
                        if values and 'mapVal' in values[0]:
                            for nutrient in values[0]['mapVal']:
                                key = nutrient.get('key', '')
                                fp_val = nutrient.get('value', {}).get('fpVal', 0.0)
                                
                                if key == 'calories':
                                    total_calories += fp_val
                                elif key == 'protein':
                                    total_protein += fp_val
                                elif key == 'fat.total':
                                    total_fat += fp_val
                                elif key == 'carbs.total':
                                    total_carbs += fp_val
            
            if meals_count == 0:
                return "🍽 Нет записей о питании за сегодня."
            
            return (
                f"🍽 Питание ({meals_count} приёмов): "
                f"🔥 {int(total_calories)} ккал | "
                f"🥩 Б: {int(total_protein)}г | "
                f"🧈 Ж: {int(total_fat)}г | "
                f"🍞 У: {int(total_carbs)}г"
            )
            
        except Exception as e:
            logger.error(f"Nutrition Summary Error: {e}")
            return f"Ошибка получения данных питания: {e}"

# --- TOOL WRAPPERS ---
async def get_health_data_tool(args): return await GoogleFitManager().get_data(args)

async def log_nutrition_tool(args): 
    """Async wrapper для записи питания в Google Fit."""
    return await GoogleFitManager().log_nutrition(args)