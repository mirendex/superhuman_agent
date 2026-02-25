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
from src.infrastructure.container import get_container

# ==========================================
# DATA MODELS (SCHEMAS)
# ==========================================

class HealthQuerySchema(BaseModel):
    metric_type: Literal["steps", "sleep", "recovery", "weight", "calories", "energy"] = Field(..., description="Metric type")
    date: str = Field(..., description="YYYY-MM-DD or 'today'")

class LogNutritionSchema(BaseModel):
    food_item_name: str = Field(..., description="Dish name")
    calories: int = Field(..., description="kcal")
    protein: float = Field(0, description="Protein (g)")
    fat: float = Field(0, description="Fat (g)")
    carbs: float = Field(0, description="Carbs (g)")
    meal_type: str = Field("unknown", description="breakfast, lunch, dinner, snack")
    # Extended nutrients (Google Fit com.google.nutrition fields)
    fat_saturated: float = Field(0, description="Saturated fat (g)")
    sugar: float = Field(0, description="Sugar (g)")
    dietary_fiber: float = Field(0, description="Dietary fiber (g)")
    sodium: float = Field(0, description="Sodium (mg)")
    cholesterol: float = Field(0, description="Cholesterol (mg)")
    potassium: float = Field(0, description="Potassium (mg)")

# ==========================================
# GOOGLE FIT MANAGER
# ==========================================

class GoogleFitManager:
    _instance = None
    _MERGE_STEPS = "derived:com.google.step_count.delta:com.google.android.gms:merge_step_deltas"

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
            
        # Timezone is important for correct local-time rendering
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        # If authorization succeeds, build real service; otherwise use a mock
        if self.creds:
            self.service = build('fitness', 'v1', credentials=self.creds)
        else:
            self.service = MagicMock()  # CI/CD mode

    async def _execute_async(self, request):
        """Run sync Google API request in executor without blocking event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    # ── LOW-LEVEL PRIMITIVES ──────────────────────────────────────────────
    # Single-responsibility fetchers — all higher-level methods delegate here.
    # Change source IDs, bucket sizes, or parsing once and every caller
    # automatically picks up the update.

    async def _fetch_steps(
        self,
        start_ms: int,
        end_ms: int,
        source_id: str | None = None,
        bucket_ms: int | None = None,
    ) -> list[int]:
        """
        Fetch steps via the Fitness Aggregation API.
        Returns a list with one total per bucket (1 element for a single-day
        window; N elements when bucket_ms=86_400_000 for daily averages).

          source_id – explicit data source.
          bucket_ms – bucket size; defaults to a single bucket for the full window.

        When neither source_id nor bucket_ms is given, tries Samsung Health /
        Galaxy Watch sources first to avoid double-counting from merge_step_deltas
        (which sums phone + watch steps), then falls back to merge_step_deltas.
        """
        if source_id is None and bucket_ms is None:
            priority_sources = [
                "com.sec.android.app.shealth",  # Samsung Health
                "samsung:SM-R",                 # Galaxy Watch
                "wear",                         # Other wearables
            ]
            try:
                req = self.service.users().dataSources().list(
                    userId="me", dataTypeName="com.google.step_count.delta"
                )
                data_sources = (await self._execute_async(req)).get("dataSource", [])
                for keyword in priority_sources:
                    for ds in data_sources:
                        ds_id = ds.get("dataStreamId", "")
                        if keyword.lower() in ds_id.lower():
                            try:
                                result = await self._fetch_steps(start_ms, end_ms, source_id=ds_id)
                                if sum(result) > 0:
                                    return result
                            except Exception:
                                continue
            except Exception:
                pass
            # Fallback: merge_step_deltas

        body = {
            "aggregateBy": [{
                "dataTypeName": "com.google.step_count.delta",
                "dataSourceId": source_id or self._MERGE_STEPS,
            }],
            "bucketByTime": {"durationMillis": bucket_ms or (end_ms - start_ms)},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        req  = self.service.users().dataset().aggregate(userId="me", body=body)
        resp = await self._execute_async(req)
        result = []
        for b in resp.get("bucket", []):
            total = sum(
                p["value"][0].get("intVal", 0)
                for ds in b.get("dataset", [])
                for p  in ds.get("point", [])
            )
            result.append(total)
        return result

    async def _fetch_calories(self, start_ms: int, end_ms: int) -> float:
        """Fetch total active calories expended in the given window."""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.calories.expended"}],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        req  = self.service.users().dataset().aggregate(userId="me", body=body)
        resp = await self._execute_async(req)
        return sum(
            p["value"][0].get("fpVal", 0.0)
            for b  in resp.get("bucket", [])
            for ds in b.get("dataset", [])
            for p  in ds.get("point", [])
        )

    async def _fetch_sleep_segments(self, start_ms: int, end_ms: int) -> list[dict]:
        """
        Fetch raw sleep segments from Google Fit.
        Returns list of {"type": int, "start_ns": int, "end_ns": int}.
        Types: 1=Awake-in-bed, 2=Sleep, 4=Light, 5=Deep, 6=REM.
        """
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.sleep.segment"}],
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        req  = self.service.users().dataset().aggregate(userId="me", body=body)
        resp = await self._execute_async(req)
        return [
            {
                "type":     p["value"][0]["intVal"],
                "start_ns": int(p["startTimeNanos"]),
                "end_ns":   int(p["endTimeNanos"]),
            }
            for b  in resp.get("bucket", [])
            for ds in b.get("dataset", [])
            for p  in ds.get("point", [])
        ]

    async def _fetch_hr_hourly(self, start_ms: int, end_ms: int) -> list[float]:
        """Fetch hourly average heart rate values in the given window."""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.heart_rate.bpm"}],
            "bucketByTime": {"durationMillis": 3_600_000},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        req  = self.service.users().dataset().aggregate(userId="me", body=body)
        resp = await self._execute_async(req)
        return [
            p["value"][0]["fpVal"]
            for b  in resp.get("bucket", [])
            for ds in b.get("dataset", [])
            for p  in ds.get("point", [])
            if "fpVal" in p["value"][0]
        ]

    async def _fetch_hr_daily_mins(self, start_ms: int, end_ms: int) -> list[float]:
        """Fetch daily minimum heart rate (RHR proxy). One value per day."""
        body = {
            "aggregateBy": [{"dataTypeName": "com.google.heart_rate.bpm"}],
            "bucketByTime": {"durationMillis": 86_400_000},
            "startTimeMillis": start_ms,
            "endTimeMillis": end_ms,
        }
        req  = self.service.users().dataset().aggregate(userId="me", body=body)
        resp = await self._execute_async(req)
        daily_mins = []
        for b in resp.get("bucket", []):
            pts = [
                p["value"][0]["fpVal"]
                for ds in b.get("dataset", [])
                for p  in ds.get("point", [])
                if "fpVal" in p["value"][0]
            ]
            if pts:
                daily_mins.append(min(pts))
        return daily_mins

    async def _fetch_hrv_rmssd(self, start_ms: int, end_ms: int) -> list[float]:
        """
        Fetch HRV RMSSD values from Google Fit.

        Uses ``com.google.heart_rate.variability.rmssd`` data type.
        Returns a list of RMSSD readings (ms) in the given window.
        If the user's wearable does not record HRV (e.g. watch not worn
        at night), returns an empty list (graceful degradation).
        """
        try:
            body = {
                "aggregateBy": [{"dataTypeName": "com.google.heart_rate.variability.rmssd"}],
                "bucketByTime": {"durationMillis": 86_400_000},
                "startTimeMillis": start_ms,
                "endTimeMillis": end_ms,
            }
            req  = self.service.users().dataset().aggregate(userId="me", body=body)
            resp = await self._execute_async(req)
            values: list[float] = []
            for b in resp.get("bucket", []):
                for ds in b.get("dataset", []):
                    for p in ds.get("point", []):
                        for v in p.get("value", []):
                            fp = v.get("fpVal")
                            if fp is not None and fp > 0:
                                values.append(fp)
            return values
        except Exception as e:
            logger.warning(f"HRV RMSSD fetch error (graceful degradation): {e}")
            return []

    # --- UNIVERSAL DATA FETCH METHOD ---

    async def get_data(self, args: dict):
        try:
            data = HealthQuerySchema(**args)
            
            # Handle 'today'
            if data.date.lower() == 'today':
                target_date = pendulum.now(tz=self.user_tz)
            else:
                target_date = pendulum.parse(data.date, tz=self.user_tz)
            
            day_start = int(target_date.start_of('day').timestamp() * 1000)
            day_end = int(target_date.end_of('day').timestamp() * 1000)

            if data.metric_type == "steps":
                return await self._get_steps_corrected(day_start, day_end)
            
            elif data.metric_type == "sleep":
                # Search sleep from yesterday 12:00 to today 23:59 (to include night sleep)
                search_start = int(target_date.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                return await self._get_sleep(search_start, day_end, target_date)
            
            elif data.metric_type == "recovery":
                return await self.get_recovery_status()
            
            elif data.metric_type == "weight":
                return await self.get_weight_trend()
            
            elif data.metric_type == "calories":
                return await self.get_calories_expended(day_start, day_end)

            elif data.metric_type == "energy":
                return await self.get_energy_score()
                
        except Exception as e:
            return f"Health API error: {e}"

    # --- 1. RECOVERY & HEART RATE (BIOMETRICS) ---

    async def get_recovery_status(self) -> str:
        """
        Return resting heart rate (RHR) vs personal 7-day baseline.
        Energy-state conclusions are made by main loop/LLM with sleep context.
        """
        try:
            now      = pendulum.now(tz=self.user_tz)
            end_ms   = int(now.timestamp() * 1000)
            start_ms = int(now.subtract(hours=24).timestamp() * 1000)

            hourly_averages = await self._fetch_hr_hourly(start_ms, end_ms)
            if not hourly_averages:
                return "No heart rate data."
            resting_hr_today = min(hourly_averages)

            week_end_ms   = int(now.subtract(days=1).timestamp() * 1000)
            week_start_ms = int(now.subtract(days=8).timestamp() * 1000)
            try:
                daily_mins = await self._fetch_hr_daily_mins(week_start_ms, week_end_ms)
                personal_baseline = sum(daily_mins) / len(daily_mins) if daily_mins else 65.0
            except Exception:
                personal_baseline = 65.0

            diff = resting_hr_today - personal_baseline
            if diff > 7:
                trend_emoji, trend_text = "📈", f"elevated +{int(diff)} vs your norm"
            elif diff < -7:
                trend_emoji, trend_text = "📉", f"below your norm by {int(abs(diff))}"
            else:
                trend_emoji, trend_text = "➡️", "within personal norm"

            return (
                f"Resting pulse: {int(resting_hr_today)} bpm "
                f"({trend_emoji} {trend_text}; personal baseline ~{int(personal_baseline)} bpm)"
            )
        except Exception as e:
            return f"RHR analysis error: {e}"

    # --- 2. WEIGHT TRACKING ---

    async def get_weight_trend(self) -> str:
        """Get latest weight and 30-day change."""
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
            
            if not points: return "No weight data for the last 30 days."
            
            current = points[-1]
            start = points[0]
            diff = current - start
            return f"⚖️ Weight: {current:.1f} kg (30-day change: {diff:+.1f} kg)"
        except Exception as e:
            return f"Weight Error: {e}"

    # --- 3. CALORIES (ACTIVE) ---

    async def get_calories_expended(self, start_ms, end_ms) -> str:
        """Return calories expended."""
        try:
            return f"{int(await self._fetch_calories(start_ms, end_ms))}"
        except Exception:
            return "0"

    # --- 4. AGGREGATION METHODS (STEPS & SLEEP) ---

    async def get_avg_steps(self, days: int = 7) -> str:
        """Compute average step count over the last N days."""
        try:
            end_dt   = pendulum.now(tz=self.user_tz).end_of('day')
            start_dt = end_dt.subtract(days=days).start_of('day')
            daily = await self._fetch_steps(
                int(start_dt.timestamp() * 1000),
                int(end_dt.timestamp() * 1000),
                bucket_ms=86_400_000,
            )
            valid = [v for v in daily if v > 0]
            if not valid:
                return "0 (no data)"
            return f"{int(sum(valid) / len(valid))} steps/day"
        except Exception as e:
            logger.error(f"Avg Steps Error: {e}")
            return "Step data error"

    async def get_avg_sleep(self, days: int = 7) -> str:
        """Compute average net sleep duration over N days."""
        _REAL = {2, 4, 5, 6}
        try:
            total_minutes = 0
            valid_days    = 0
            for i in range(1, days + 1):
                date_cursor = pendulum.now(self.user_tz).subtract(days=i)
                start_ms = int(date_cursor.subtract(days=1).at(12, 0, 0).timestamp() * 1000)
                end_ms   = int(date_cursor.end_of('day').timestamp() * 1000)
                try:
                    segs = await self._fetch_sleep_segments(start_ms, end_ms)
                    daily_min = sum(
                        (s["end_ns"] - s["start_ns"]) / 1e9 / 60
                        for s in segs if s["type"] in _REAL
                    )
                    if daily_min > 180:
                        total_minutes += daily_min
                        valid_days    += 1
                except Exception:
                    continue
            if valid_days == 0:
                return "No sleep data for the week."
            avg_min = int(total_minutes / valid_days)
            return f"{avg_min // 60}h {avg_min % 60}m (average over {valid_days} days)"
        except Exception as e:
            logger.error(f"Avg Sleep Error: {e}")
            return "Sleep calculation error"

    async def get_last_night_sleep(self) -> str:
        """Get last night's sleep data (for an evening report)."""
        try:
            now      = pendulum.now(tz=self.user_tz)
            start_ms = int(now.subtract(days=1).at(18, 0, 0).timestamp() * 1000)
            end_ms   = int(now.at(14, 0, 0).timestamp() * 1000)
            segs = await self._fetch_sleep_segments(start_ms, end_ms)
            total = deep = rem = 0.0
            for s in segs:
                dur = (s["end_ns"] - s["start_ns"]) / 1e9 / 60
                if   s["type"] == 5: deep  += dur; total += dur
                elif s["type"] == 6: rem   += dur; total += dur
                elif s["type"] in (4, 2):           total += dur
            if total < 60:
                return "😴 No sleep data for last night"
            h, m = int(total // 60), int(total % 60)
            if deep > 0 or rem > 0:
                quality = "😊 Good" if deep >= 60 else "😐 Not enough deep sleep"
                dh, dm  = int(deep // 60), int(deep % 60)
                rh, rm  = int(rem  // 60), int(rem  % 60)
                return f"😴 {h}h {m}m (Deep: {dh}h{dm}m, REM: {rh}h{rm}m) — {quality}"
            return f"😴 {h}h {m}m"
        except Exception as e:
            logger.error(f"Last Night Sleep Error: {e}")
            return "Sleep data retrieval error"

    # --- 5. ENERGY SCORE (inspired by Samsung Health) ---

    async def get_energy_score(self) -> str:
        """
        Calculate an Energy Score (0–100) based on last night's sleep,
        today's activity, and resting heart rate recovery — similar to
        Samsung Health's Energy Score but powered by Google Fit data.

        Weights:
          • Sleep    40%  (duration + deep/REM quality)
          • Activity 30%  (steps + active calories)
          • Recovery 30%  (RHR vs personal 7-day baseline)
        """
        now = pendulum.now(tz=self.user_tz)

        # Time windows
        sleep_start_ms = int(now.subtract(days=1).at(18, 0, 0).timestamp() * 1000)
        sleep_end_ms   = int(now.at(14, 0, 0).timestamp() * 1000)
        # Activity: use yesterday's full day so the score is meaningful even at 5 AM
        yesterday      = now.subtract(days=1)
        day_start_ms   = int(yesterday.start_of('day').timestamp() * 1000)
        day_end_ms     = int(yesterday.end_of('day').timestamp() * 1000)
        hr_start_ms    = int(now.subtract(hours=24).timestamp() * 1000)
        hr_end_ms      = int(now.timestamp() * 1000)

        # Fetch signals sequentially — googleapiclient uses httplib2 which is
        # not thread-safe; concurrent executor calls on the same service object
        # cause SSL connection errors.
        sleep_data = await self._get_sleep_raw(sleep_start_ms, sleep_end_ms)
        steps      = await self._get_steps_raw(day_start_ms, day_end_ms)
        calories   = await self._get_calories_raw(day_start_ms, day_end_ms)
        hr_data    = await self._get_rhr_raw(hr_start_ms, hr_end_ms)
        hrv_data   = await self._get_hrv_raw()

        # ── Sleep Score ──────────────────────────────────────────────────
        sleep_min = sleep_data['total_min']
        deep_min  = sleep_data['deep_min']
        rem_min   = sleep_data['rem_min']
        sleep_hours = sleep_min / 60

        if sleep_hours <= 0:
            duration_score = 0
        elif sleep_hours < 4:
            duration_score = 10
        elif sleep_hours < 5:
            duration_score = 25
        elif sleep_hours < 6:
            duration_score = 45
        elif sleep_hours < 7:
            duration_score = 65
        elif sleep_hours <= 8:
            duration_score = int(65 + (sleep_hours - 7) * 35)   # 65→100
        elif sleep_hours <= 9:
            duration_score = 100
        else:
            duration_score = max(70, int(100 - (sleep_hours - 9) * 10))  # oversleep penalty

        quality_bonus = 0
        if deep_min >= 90:
            quality_bonus += 10
        elif deep_min >= 60:
            quality_bonus += 5
        if rem_min >= 90:
            quality_bonus += 10
        elif rem_min >= 60:
            quality_bonus += 5

        sleep_score = min(100, duration_score + quality_bonus)

        # ── Activity Score ───────────────────────────────────────────────
        if steps <= 0:
            activity_score = 10
        elif steps < 2_000:
            activity_score = 20
        elif steps < 5_000:
            activity_score = int(20 + (steps - 2_000) / 3_000 * 35)   # 20→55
        elif steps < 8_000:
            activity_score = int(55 + (steps - 5_000) / 3_000 * 25)   # 55→80
        elif steps < 12_000:
            activity_score = int(80 + (steps - 8_000) / 4_000 * 20)   # 80→100
        else:
            activity_score = 100

        if calories >= 600:
            activity_score = min(100, activity_score + 5)

        # ── Recovery Score ───────────────────────────────────────────────
        rhr_today    = hr_data['rhr_today']
        rhr_baseline = hr_data['rhr_baseline']

        if rhr_today is None:
            recovery_score = 50  # neutral when no HR data
        else:
            diff = rhr_today - rhr_baseline
            if diff <= -7:
                recovery_score = 95
            elif diff <= -3:
                recovery_score = 85
            elif diff <= 3:
                recovery_score = 75
            elif diff <= 7:
                recovery_score = 55
            elif diff <= 12:
                recovery_score = 35
            else:
                recovery_score = 15

        # ── HRV adjustment ───────────────────────────────────────────────
        # If today's HRV dropped >10-15 % from the weekly average, reduce
        # recovery_score proportionally — a meaningful physiological signal.
        hrv_today    = hrv_data.get("hrv_today")
        hrv_baseline = hrv_data.get("hrv_baseline")
        hrv_drop_pct: float | None = None

        if hrv_today is not None and hrv_baseline is not None and hrv_baseline > 0:
            hrv_drop_pct = (hrv_baseline - hrv_today) / hrv_baseline * 100
            if hrv_drop_pct > 15:
                # Severe drop → heavy penalty (up to -30)
                recovery_score = max(0, recovery_score - 30)
            elif hrv_drop_pct > 10:
                # Moderate drop → medium penalty (-15)
                recovery_score = max(0, recovery_score - 15)
            elif hrv_drop_pct > 5:
                # Slight drop → small penalty (-5)
                recovery_score = max(0, recovery_score - 5)

        # ── Weighted Total ───────────────────────────────────────────────
        total_score = round(
            sleep_score    * 0.40 +
            activity_score * 0.30 +
            recovery_score * 0.30
        )

        # ── Persist to EnergyStateRepository ─────────────────────────────
        try:
            repo = get_container().energy_state_repo
            await repo.save_metrics(
                date=now.format("YYYY-MM-DD"),
                base_score=total_score,
                hrv_rmssd=hrv_today,
                resting_hr=rhr_today,
            )
        except Exception as e:
            logger.warning(f"EnergyScore – failed to persist metrics: {e}")

        # ── Level label ──────────────────────────────────────────────────
        if total_score >= 85:
            level_emoji, level_text = "⚡", "Excellent"
        elif total_score >= 70:
            level_emoji, level_text = "💚", "Good"
        elif total_score >= 55:
            level_emoji, level_text = "🟡", "Moderate"
        elif total_score >= 40:
            level_emoji, level_text = "🟠", "Low"
        else:
            level_emoji, level_text = "🔴", "Very Low"

        # ── Format sleep breakdown ───────────────────────────────────────
        if sleep_min > 30:
            s_h, s_m = int(sleep_min // 60), int(sleep_min % 60)
            sleep_line = f"{s_h}h {s_m}m"
            if deep_min > 0 or rem_min > 0:
                sleep_line += f" (🔵 {int(deep_min)}m deep, 🟣 {int(rem_min)}m REM)"
        else:
            sleep_line = "no data"

        rhr_line = f"{int(rhr_today)} bpm (baseline ~{int(rhr_baseline)} bpm)" if rhr_today else "no data"

        # ── HRV info line ────────────────────────────────────────────────
        if hrv_today is not None:
            hrv_line = f"{hrv_today:.1f} ms"
            if hrv_drop_pct is not None and hrv_drop_pct > 5:
                hrv_line += f" (⚠️ -{hrv_drop_pct:.0f}% vs baseline)"
            elif hrv_baseline is not None:
                hrv_line += f" (baseline ~{hrv_baseline:.0f} ms)"
        else:
            hrv_line = "no data"

        # ── Build progress bar ───────────────────────────────────────────
        filled = round(total_score / 10)
        bar = "█" * filled + "░" * (10 - filled)

        yesterday_label = yesterday.format("DD MMM", locale="en")

        return (
            f"{level_emoji} <b>Energy Score: {total_score}/100</b> — {level_text}\n"
            f"<code>[{bar}]</code>\n\n"
            f"📊 <b>Components:</b>\n"
            f"• 😴 Sleep      <b>{int(sleep_score)}/100</b>   {sleep_line}\n"
            f"• 🏃 Activity   <b>{int(activity_score)}/100</b>   {steps:,} steps · {int(calories)} kcal   <i>(yesterday, {yesterday_label})</i>\n"
            f"• 💓 Recovery   <b>{int(recovery_score)}/100</b>   {rhr_line}\n"
            f"• 📈 HRV RMSSD  {hrv_line}\n\n"
            f"<i>Weights: sleep 40 % · activity 30 % · recovery 30 %</i>"
        )

    # ── Raw data helpers for Energy Score ────────────────────────────────

    async def _get_sleep_raw(self, start_ms: int, end_ms: int) -> dict:
        """Return raw sleep durations in minutes as a dict."""
        result = {"total_min": 0.0, "deep_min": 0.0, "rem_min": 0.0, "light_min": 0.0}
        try:
            segs = await self._fetch_sleep_segments(start_ms, end_ms)
            for s in segs:
                dur = (s["end_ns"] - s["start_ns"]) / 1e9 / 60
                if   s["type"] == 5: result["deep_min"]  += dur; result["total_min"] += dur
                elif s["type"] == 6: result["rem_min"]   += dur; result["total_min"] += dur
                elif s["type"] == 4: result["light_min"] += dur; result["total_min"] += dur
                elif s["type"] == 2:                              result["total_min"] += dur
        except Exception as e:
            logger.warning(f"EnergyScore – sleep fetch error: {e}")
        return result

    async def _get_steps_raw(self, start_ms: int, end_ms: int) -> int:
        """Return total step count for the given window."""
        try:
            return sum(await self._fetch_steps(start_ms, end_ms))
        except Exception as e:
            logger.warning(f"EnergyScore – steps fetch error: {e}")
            return 0

    async def _get_calories_raw(self, start_ms: int, end_ms: int) -> float:
        """Return total active calories expended for the given window."""
        try:
            return await self._fetch_calories(start_ms, end_ms)
        except Exception as e:
            logger.warning(f"EnergyScore – calories fetch error: {e}")
            return 0.0

    async def _get_rhr_raw(self, start_ms: int, end_ms: int) -> dict:
        """Return today's RHR and 7-day baseline as a dict."""
        now    = pendulum.now(tz=self.user_tz)
        result = {"rhr_today": None, "rhr_baseline": 65.0}
        try:
            hourly = await self._fetch_hr_hourly(start_ms, end_ms)
            if hourly:
                result["rhr_today"] = min(hourly)
        except Exception as e:
            logger.warning(f"EnergyScore – HR today fetch error: {e}")
        try:
            week_end_ms   = int(now.subtract(days=1).timestamp() * 1000)
            week_start_ms = int(now.subtract(days=8).timestamp() * 1000)
            daily_mins = await self._fetch_hr_daily_mins(week_start_ms, week_end_ms)
            if daily_mins:
                result["rhr_baseline"] = sum(daily_mins) / len(daily_mins)
        except Exception as e:
            logger.warning(f"EnergyScore – HR baseline fetch error: {e}")
        return result

    async def _get_hrv_raw(self) -> dict:
        """
        Return today's HRV RMSSD and 7-day baseline as a dict.

        Keys:
            hrv_today    – latest RMSSD value (ms) or None
            hrv_baseline – 7-day average RMSSD (ms) or None
        """
        now = pendulum.now(tz=self.user_tz)
        result: dict = {"hrv_today": None, "hrv_baseline": None}

        try:
            # Today's HRV (last 24 h)
            end_ms   = int(now.timestamp() * 1000)
            start_ms = int(now.subtract(hours=24).timestamp() * 1000)
            today_vals = await self._fetch_hrv_rmssd(start_ms, end_ms)
            if today_vals:
                result["hrv_today"] = sum(today_vals) / len(today_vals)
        except Exception as e:
            logger.warning(f"EnergyScore – HRV today fetch error: {e}")

        try:
            # 7-day baseline (days -8 … -1)
            week_end_ms   = int(now.subtract(days=1).timestamp() * 1000)
            week_start_ms = int(now.subtract(days=8).timestamp() * 1000)
            baseline_vals = await self._fetch_hrv_rmssd(week_start_ms, week_end_ms)
            if baseline_vals:
                result["hrv_baseline"] = sum(baseline_vals) / len(baseline_vals)
        except Exception as e:
            logger.warning(f"EnergyScore – HRV baseline fetch error: {e}")

        return result

    # --- INTERNAL HELPERS ---

    async def _get_steps_corrected(self, start_ms, end_ms):
        """Retrieve steps, preferring a wearable source. Returns formatted string."""
        try:
            return f"👣 Steps: {sum(await self._fetch_steps(start_ms, end_ms))}"
        except Exception as e:
            return f"Step retrieval error: {e}"

    async def _get_sleep(self, start_ms, end_ms, target_date_obj):
        """
        Analyze sleep in detail: bedtime, wake time, and net sleep.
        """
        try:
            ALL_SLEEP_TYPES = {1, 2, 4, 5, 6}
            REAL_SLEEP_TYPES = {2, 4, 5, 6}

            raw = await self._fetch_sleep_segments(start_ms, end_ms)
            segments = [
                {"start": s["start_ns"], "end": s["end_ns"], "type": s["type"]}
                for s in raw if s["type"] in ALL_SLEEP_TYPES
            ]

            if not segments:
                return f"No sleep data for {target_date_obj.to_date_string()}."

            segments.sort(key=lambda x: x["start"])

            # Group segments into sessions (gap > 2 hours = new session)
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

            # Find session that ended this morning (or during target day)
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
                 return f"Sleep for {target_date_obj.format('DD.MM')} not found."

            # Calculations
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
                f"🛏 <b>Sleep for {target_date_obj.format('DD.MM')}:</b>\n"
                f"• Bedtime: {bed_start_dt.format('HH:mm')}\n"
                f"• Wake-up: {bed_end_dt.format('HH:mm')}\n"
                f"• <b>Time in bed:</b> {bed_h} h {bed_m} min\n"
                f"• <b>Net sleep:</b> {real_h} h {real_m} min"
            )
            
        except Exception as e:
            return f"Sleep processing error: {e}"

    # --- NUTRITION LOGGING (FOOD) ---

    async def _get_or_create_nutrition_datasource(self):
        try:
            request = self.service.users().dataSources().list(userId="me", dataTypeName="com.google.nutrition")
            data_sources = await self._execute_async(request)
            for ds in data_sources.get("dataSource", []):
                if "LifeOS_Nutrition_v3" in ds.get("dataStreamName", ""):
                    return ds["dataStreamId"]
        except Exception:
            pass
        
        body = {
            "dataStreamName": "LifeOS_Nutrition_v3", 
            "type": "raw", 
            "application": {"name": "LifeOS Agent", "version": "1"},
            "dataType": {

                "name": "com.google.nutrition"
            },
            "device": {"manufacturer": "LifeOS", "model": "Agent", "type": "unknown", "uid": "lifeos_agent_device_v3", "version": "1"}
        }
        try:
            request = self.service.users().dataSources().create(userId="me", body=body)
            created_ds = await self._execute_async(request)
            return created_ds['dataStreamId']
        except Exception as e:
            raise e

    def _detect_meal_type(self) -> str:
        """Automatically detect meal type based on time of day."""
        now = pendulum.now(tz=self.user_tz)
        hour = now.hour
        
        # Updated logic (extended lunch window)
        if 4 <= hour < 12:
            return "breakfast"  # Breakfast: 04:00 - 11:59
        elif 12 <= hour < 17:
            return "lunch"      # Lunch: 12:00 - 16:59 (includes 13:00)
        elif 17 <= hour < 22:
            return "dinner"     # Dinner: 17:00 - 21:59
        elif 22 <= hour or hour < 4:
            return "snack"      # Night snack
        else:
            return "snack"

    async def log_nutrition(self, args: dict):
        try:
            data = LogNutritionSchema(**args)
            datasource_id = await self._get_or_create_nutrition_datasource()
            
            now_ns = time.time_ns()
            end_ns = now_ns + 1000000000 
            dataset_id = f"{now_ns}-{end_ns}"
            
            # Base macros – always present
            nutrients: dict = {
                "calories": float(data.calories),
                "protein": float(data.protein),
                "fat.total": float(data.fat),
                "carbs.total": float(data.carbs),
            }
            # Extended nutrients – include only when value > 0
            optional_nutrients = {
                "fat.saturated": data.fat_saturated,
                "sugar": data.sugar,
                "dietary_fiber": data.dietary_fiber,
                "sodium": data.sodium,
                "cholesterol": data.cholesterol,
                "potassium": data.potassium,
            }
            for key, val in optional_nutrients.items():
                if val and val > 0:
                    nutrients[key] = float(val)
            
            # Auto-detect meal type
            meal_type = data.meal_type
            if meal_type == "unknown" or not meal_type:
                meal_type = self._detect_meal_type()
            
            # 1=unknown, 2=breakfast, 3=lunch, 4=dinner, 5=snack
            meal_map = {"breakfast": 2, "lunch": 3, "dinner": 4, "snack": 5}
            meal_val = meal_map.get(meal_type, 5)
            
            # English names for display
            meal_names = {
                "breakfast": "🌅 Breakfast",
                "lunch": "☀️ Lunch", 
                "dinner": "🌙 Dinner",
                "snack": "🍎 Snack"
            }
            meal_display = meal_names.get(meal_type, "🍽 Meal")
            
            point = {
                "dataTypeName": "com.google.nutrition", 
                "startTimeNanos": now_ns, 
                "endTimeNanos": end_ns, 
                "value": [
                    {"mapVal": [{"key": k, "value": {"fpVal": v}} for k, v in nutrients.items()]}, 
                    {"intVal": meal_val}, 
                    {"stringVal": data.food_item_name}  # correct field name per REST API reference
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
            
            # Short response: macros and status
            return (
                f"✅ <b>Saved to Google Fit</b>\n\n"
                f"🍽 <b>{data.food_item_name}</b>\n"
                f"📍 {meal_display} (Auto: {meal_type})\n\n"
                f"📊 <b>Macros:</b>\n"
                f"• 🔥 Calories: <b>{data.calories}</b> kcal\n"
                f"• 🥩 Protein: <b>{data.protein}</b> g\n"
                f"• 🧈 Fat: <b>{data.fat}</b> g\n"
                f"• 🍞 Carbs: <b>{data.carbs}</b> g"
            )
        except Exception as e:
            logger.error(f"Fit Write Error: {e}")
            return f"Nutrition logging error: {e}"

    async def get_today_nutrition_summary(self) -> str:
        """Summarize today's nutrients from Google Fit."""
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
            
            # Initialize counters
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
                        
                        # First value is mapVal with nutrients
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
                return "🍽 No nutrition entries for today."
            
            return (
                f"🍽 Nutrition ({meals_count} meals): "
                f"🔥 {int(total_calories)} kcal | "
                f"🥩 P: {int(total_protein)}g | "
                f"🧈 F: {int(total_fat)}g | "
                f"🍞 C: {int(total_carbs)}g"
            )
            
        except Exception as e:
            logger.error(f"Nutrition Summary Error: {e}")
            return f"Nutrition data retrieval error: {e}"

# --- TOOL WRAPPERS ---
async def get_health_data_tool(args): return await GoogleFitManager().get_data(args)

async def log_nutrition_tool(args): 
    """Async wrapper for logging nutrition to Google Fit."""
    return await GoogleFitManager().log_nutrition(args)


async def log_subjective_energy_tool(args: dict) -> str:
    """
    Record user's subjective energy rating (1-5) for today.

    Persists the score into EnergyStateRepository.subjective_feel.
    """
    score = args.get("score")
    notes = args.get("notes", "")

    if score is None or not (1 <= int(score) <= 5):
        return "⚠️ Score must be between 1 and 5."

    score = int(score)

    try:
        import pendulum, os
        user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        today = pendulum.now(tz=user_tz).format("YYYY-MM-DD")

        repo = get_container().energy_state_repo
        await repo.save_metrics(date=today, subjective_feel=score)
    except Exception as e:
        logger.error(f"log_subjective_energy error: {e}")
        return f"⚠️ Failed to save energy rating: {e}"

    labels = {1: "Exhausted 🪫", 2: "Low 🔋", 3: "Moderate ⚡", 4: "Good 💚", 5: "Full of energy ⚡⚡"}
    label = labels.get(score, str(score))

    result = f"✅ Subjective energy logged: {label} ({score}/5)"
    if notes:
        result += f"\n📝 Notes: {notes}"
    return result