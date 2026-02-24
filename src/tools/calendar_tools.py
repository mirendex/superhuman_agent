import os
import re
import json
import asyncio
import pendulum
from typing import Optional, List, Dict, Literal
from pydantic import BaseModel, Field
from googleapiclient.discovery import build
from loguru import logger
from unittest.mock import MagicMock

from src.infrastructure.google_auth import GoogleAuthService
# Import notification service for creating check-ins
from src.tools.notification_tools import get_notification_service

# Google Calendar color map
COLOR_MAP = {
    "sleep": "1",      # Lavender
    "rest": "2",       # Sage
    "english": "3",    # Grape
    "chores": "4",     # Flamingo
    "banana": "5",     # Banana
    "sport": "6",      # Tangerine
    "college": "7",    # Peacock
    "transport": "8",  # Graphite
    "work": "9",       # Blueberry
    "nutrition": "10", # Basil
}

# Category design system
CATEGORY_EMOJI = {
    "work": "👔",      
    "english": "🇬🇧",    
    "college": "🎓",    
    "rest": "🍿",       
    "chores": "🏠",     
    "banana": "🍌",
    "nutrition": "🍏",
    "sport": "🏃",
    "sleep": "💤",     
    "transport": "🚗",
    "unknown": "📌"
}

# ==========================================
# SCHEMAS (PYDANTIC)
# ==========================================

# Define allowed categories once for Literal reuse
CategoryType = Literal[
    "work", "english", "college", "rest", "chores", 
    "banana", "sleep", "transport", "nutrition", "sport"
]

class CalendarEventSchema(BaseModel):
    summary: str = Field(..., description="Event title")
    start_time: str = Field(..., description="ISO: YYYY-MM-DDTHH:MM:SS or YYYY-MM-DD (all-day)")
    duration_minutes: Optional[int] = Field(None, description="Duration (min). Defaults to 60 if omitted")
    color_category: CategoryType = Field(
        "work",  # sensible default when LLM omits the field
        description="Category: work, english, college, rest, chores, banana, sleep, transport, nutrition, sport"
    )
    auto_resolve: bool = Field(True, description="Automatically search slot on conflict")

class FindSlotsSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    duration_minutes: int = Field(..., description="Required duration")
    part_of_day: Literal["morning", "afternoon", "evening", "any"] = Field(
        "any", 
        description="morning (6-12), afternoon (12-18), evening (18-23), any"
    )

class DeleteEventSchema(BaseModel):
    event_id: str = Field(..., description="Event ID")

class UpdateEventSchema(BaseModel):
    event_id: str = Field(..., description="Event ID")
    summary: Optional[str] = Field(None, description="New title")
    start_time: Optional[str] = Field(None, description="New start time (ISO)")
    end_time: Optional[str] = Field(None, description="New end time (ISO)")
    duration_minutes: Optional[int] = Field(None, description="New duration")
    color_category: Optional[CategoryType] = Field(None, description="New category")

class BatchScheduleSchema(BaseModel):
    moves: List[Dict[str, str]] = Field(..., description="List of moves: [{'event_id': '...', 'new_start_time': 'ISO...', 'new_end_time': 'ISO...'}]")

class ShiftDaySchema(BaseModel):
    source_date: str = Field(..., description="YYYY-MM-DD source day")
    target_date: str = Field(..., description="YYYY-MM-DD target day")

class OptimizeScheduleSchema(BaseModel):
    date: str = Field(..., description="YYYY-MM-DD")
    buffer_minutes: int = Field(10, description="Minimum gap between tasks")

# ==========================================
# SCHEMAS FOR TASKS API
# ==========================================

class CreateTaskSchema(BaseModel):
    title: str = Field(..., description="Task title")
    notes: Optional[str] = Field(None, description="Description/notes")
    # CHANGED: require full ISO datetime format
    due_datetime: Optional[str] = Field(None, description="Deadline with time (ISO: YYYY-MM-DDTHH:MM:SS)")
    task_list_name: Optional[str] = Field(None, description="Task list name (default: primary)")

class UpdateTaskSchema(BaseModel):
    task_id: str = Field(..., description="Task ID")
    title: Optional[str] = Field(None, description="New title")
    notes: Optional[str] = Field(None, description="New notes")
    # CHANGED: require full ISO datetime format
    due_datetime: Optional[str] = Field(None, description="New deadline with time (ISO: YYYY-MM-DDTHH:MM:SS)")
    completed: Optional[bool] = Field(None, description="Mark as completed")
    task_list_name: Optional[str] = Field(None, description="Task list name")

class DeleteTaskSchema(BaseModel):
    task_id: str = Field(..., description="Task ID")
    task_list_name: Optional[str] = Field(None, description="Task list name")

class ListTasksSchema(BaseModel):
    task_list_name: Optional[str] = Field(None, description="Task list name (default: primary)")
    show_completed: bool = Field(False, description="Show completed tasks")

class CreateSubtaskSchema(BaseModel):
    parent_task_id: str = Field(..., description="Full task ID of the parent task (get from list_tasks)")
    title: str = Field(..., description="Subtask title")
    notes: Optional[str] = Field(None, description="Description/notes")
    due_datetime: Optional[str] = Field(None, description="Deadline ISO: YYYY-MM-DDTHH:MM:SS")
    task_list_name: Optional[str] = Field(None, description="Task list name (default: primary)")

class ListSubtasksSchema(BaseModel):
    parent_task_id: str = Field(..., description="Full task ID of the parent task")
    task_list_name: Optional[str] = Field(None, description="Task list name (default: primary)")

class MoveTaskSchema(BaseModel):
    task_id: str = Field(..., description="Full task ID to move (get from list_tasks)")
    parent_task_id: Optional[str] = Field(
        None,
        description="New parent task ID (to make it a subtask), or omit/null to make it top-level"
    )
    task_list_name: Optional[str] = Field(None, description="Task list name (default: primary)")

# ==========================================
# CALENDAR MANAGER
# ==========================================

class GoogleCalendarManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(GoogleCalendarManager, cls).__new__(cls)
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
            
        self.user_tz = os.getenv("USER_TIMEZONE", "UTC")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        if self.creds:
            self.service = build('calendar', 'v3', credentials=self.creds)
        else:
            self.service = MagicMock()  # Mode for tests/CI without tokens

    def _auth_required_message(self) -> str | None:
        self._refresh_credentials()
        if not self.creds:
            return "🔴 Google is not connected. Use /auth to connect."
        return None

    async def _execute_async(self, request):
        """Execute synchronous Google API request in executor without blocking event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    async def _get_raw_events(self, start_dt: pendulum.DateTime, end_dt: pendulum.DateTime) -> List[Dict]:
        """Get raw list of events from Google API."""
        try:
            request = self.service.events().list(
                calendarId='primary', 
                timeMin=start_dt.isoformat(), 
                timeMax=end_dt.isoformat(),
                singleEvents=True, 
                orderBy='startTime'
            )
            events_result = await self._execute_async(request)
            return events_result.get('items', [])
        except Exception as e:
            logger.error(f"Google API Error: {e}")
            return []

    async def get_event(self, event_id: str) -> Optional[Dict]:
        """Get full event information by ID."""
        try:
            request = self.service.events().get(calendarId='primary', eventId=event_id)
            return await self._execute_async(request)
        except Exception as e:
            logger.error(f"Error fetching event {event_id}: {e}")
            return None

    # --- 1. EVENT LIST (SMART FORMATTING) ---
    async def list_events(self, date_str: str, days: int = 1) -> str:
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg
            now = pendulum.now(tz=self.user_tz)
            target_start = pendulum.parse(date_str, tz=self.user_tz).start_of('day')
            fetch_start = target_start.subtract(hours=24)
            fetch_end = target_start.add(days=days).end_of('day')
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            if not events: return f"🗓 Calendar is empty from {date_str}."

            report = f"📅 EVENT LIST (⏰ Now: {now.format('HH:mm')}):\n"
            current_day = ""
            visible_events = []
            range_start_ts = target_start.timestamp()
            range_end_ts = fetch_end.timestamp()

            for event in events:
                if 'dateTime' in event['start']:
                    ev_start = pendulum.parse(event['start']['dateTime']).timestamp()
                    ev_end = pendulum.parse(event['end']['dateTime']).timestamp()
                elif 'date' in event['start']:
                    ev_start = pendulum.parse(event['start']['date']).timestamp()
                    ev_end = pendulum.parse(event['end']['date']).timestamp()
                else:
                    continue
                
                if ev_end > range_start_ts and ev_start < range_end_ts:
                    visible_events.append(event)

            for event in visible_events:
                summary = event.get('summary', 'Untitled')
                event_id = event.get('id', 'no-id')
                
                if 'date' in event['start']:
                    dt = pendulum.parse(event['start']['date'])
                    day_str = dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    report += f"[ID: {event_id}] 🛑 ALL DAY BUSY | {summary}\n"
                else:
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    day_str = start_dt.format("DD.MM (dddd)")
                    if day_str != current_day:
                        report += f"\n=== {day_str} ===\n"
                        current_day = day_str
                    
                    duration_hours = end_dt.diff(start_dt).in_hours()
                    
                    icon = "📌"
                    lower_sum = summary.lower()
                    if "sleep" in lower_sum: icon = "💤"
                    elif "work" in lower_sum or "code" in lower_sum: icon = "👔"
                    elif "gym" in lower_sum or "sport" in lower_sum or "workout" in lower_sum: icon = "🏋️‍♂️"
                    elif "university" in lower_sum or "college" in lower_sum or "lecture" in lower_sum: icon = "🎓"
                    elif "shop" in lower_sum or "home" in lower_sum or "clean" in lower_sum: icon = "🏠"
                    elif "food" in lower_sum or "breakfast" in lower_sum or "lunch" in lower_sum: icon = "🍌"
                    elif "road" in lower_sum or "transport" in lower_sum: icon = "🚗"
                    elif "english" in lower_sum: icon = "🇬🇧"
                    
                    if start_dt.date() != now.date():
                        status_icon = "🕒"
                        state_mark = ""
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    elif end_dt < now:
                        status_icon = "✅"
                        state_mark = "[DONE]"
                        time_str = f"~{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}~"
                    elif start_dt <= now <= end_dt:
                        status_icon = "🔥"
                        state_mark = "◀️ [IN PROGRESS]"
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    else:
                        status_icon = "🕒"
                        state_mark = ""
                        time_str = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    
                    if duration_hours >= 24 or start_dt.day != end_dt.day:
                        report += f"[ID: {event_id}] 🛑 {icon} LONG EVENT (Until {end_dt.format('DD.MM HH:mm')}) | <b>{summary}</b> {state_mark}\n"
                    else:
                        report += f"[ID: {event_id}] {status_icon} {time_str} | {icon} <b>{summary}</b> {state_mark}\n"
        
            return report
        except Exception as e:
            return f"Error listing events: {e}"

    # --- 1.5. COMPACT LIST ---
    async def get_compact_events(self, date: str, days: int = 2, max_events: int = 15) -> str:
        """
        Return compact calendar view to save tokens.
        Format: "HH:MM-HH:MM Title" without IDs/icons/statuses.
        
        Args:
            date: Start date (YYYY-MM-DD)
            days: Number of days
            max_events: Maximum number of events (truncates the rest)
        """
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg
            start = pendulum.parse(date, tz=self.user_tz).start_of('day')
            end = start.add(days=days).end_of('day')
            events = await self._get_raw_events(start, end)
            
            if not events: return "No events."
            
            now = pendulum.now(self.user_tz)
            lines = []
            current_day = None
            event_count = 0
            
            for event in events:
                if event_count >= max_events:
                    remaining = len(events) - max_events
                    lines.append(f"... and {remaining} more events")
                    break
                
                summary = event.get('summary', 'Untitled')[:30]
                
                if 'date' in event['start']:
                    day_str = pendulum.parse(event['start']['date']).format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    lines.append(f"  🔸 All day: {summary}")
                else:
                    start_dt = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    end_dt = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    
                    day_str = start_dt.format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    
                    marker = "▶️" if start_dt <= now <= end_dt else "  "
                    time_range = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    lines.append(f"{marker}{time_range} {summary}")
                
                event_count += 1
            
            return "\n".join(lines)
        except Exception as e:
                return f"Error: {e}"

            # --- 2. FIND SLOTS ---
    async def find_slots(self, args: dict) -> str:
        try:
            data = FindSlotsSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            day_start = target_date.start_of('day')
            day_end = target_date.end_of('day').subtract(hours=1)
            
            fetch_start = day_start.subtract(hours=24)
            events = await self._get_raw_events(fetch_start, day_end.add(hours=24))
            
            MANDATORY_BUFFER = 15 
            available_slots = []
            current_pointer = day_start.add(hours=7)
            
            def is_in_part(dt):
                h = dt.hour
                if data.part_of_day == "morning": return 6 <= h < 12
                if data.part_of_day == "afternoon": return 12 <= h < 18
                if data.part_of_day == "evening": return 18 <= h < 23
                return True

            blocking_intervals = []
            for event in events:
                if event.get('transparency') == 'transparent': continue
                
                if 'date' in event['start']:
                    ev_s = pendulum.parse(event['start']['date'])
                    ev_e = pendulum.parse(event['end']['date']) 
                    if ev_s <= day_end and ev_e > day_start:
                        return f"❌ Full day {data.date} is occupied by event: '{event.get('summary')}'"
                
                elif 'dateTime' in event['start']:
                    s = pendulum.parse(event['start']['dateTime']).in_timezone(self.user_tz)
                    e = pendulum.parse(event['end']['dateTime']).in_timezone(self.user_tz)
                    if s < day_end and e > day_start:
                        blocking_intervals.append((s, e))

            blocking_intervals.sort(key=lambda x: x[0])

            for start_blk, end_blk in blocking_intervals:
                if current_pointer >= start_blk and current_pointer < end_blk:
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)
                    continue
                
                if start_blk > current_pointer:
                    gap = start_blk.diff(current_pointer).in_minutes()
                    if gap >= (data.duration_minutes + MANDATORY_BUFFER) and is_in_part(current_pointer):
                        suggestion = current_pointer
                        slot_end = suggestion.add(minutes=data.duration_minutes)
                        available_slots.append(f"{suggestion.format('HH:mm')} - {slot_end.format('HH:mm')}")
                    
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)

            final_gap = day_end.diff(current_pointer).in_minutes()
            if final_gap >= data.duration_minutes and is_in_part(current_pointer):
                slot_end = current_pointer.add(minutes=data.duration_minutes)
                available_slots.append(f"{current_pointer.format('HH:mm')} - {slot_end.format('HH:mm')}")

            if not available_slots:
                return f"❌ No available slot on {data.date}."
            
            return f"✅ SLOTS ({data.date}):\n" + "\n".join([f"• {s}" for s in available_slots[:5]])

        except Exception as e:
            return f"Error finding slots: {e}"

    # --- 3. CREATE EVENT + PROACTIVE CHECK-IN ---
    def _parse_user_datetime(self, time_str: str) -> pendulum.DateTime:
        # Normalize strings like "2026-02-25T13:30:00Z+07:00" → "2026-02-25T13:30:00+07:00"
        # LLM sometimes appends both 'Z' and an explicit offset; strip the embedded Z.
        clean_time = re.sub(r'Z([+-]\d{2}:\d{2})$', r'\1', time_str.strip())
        # Strip a remaining standalone trailing 'Z' (plain UTC notation)
        clean_time = clean_time.rstrip('Z')
        has_explicit_offset = '+' in clean_time[10:] or clean_time[10:].count('-') > 0
        if has_explicit_offset:
            parsed = pendulum.parse(clean_time)
            result = parsed.in_timezone(self.user_tz)
        else:
            result = pendulum.parse(clean_time, tz=self.user_tz)
        return result

    def _is_date_only(self, time_str: str) -> bool:
        value = (time_str or "").strip()
        return "T" not in value and " " not in value

    async def create_event(self, args: dict, dry_run: bool = False):
        try:
            data = CalendarEventSchema(**args)
            is_all_day = self._is_date_only(data.start_time)
            start_dt = self._parse_user_datetime(data.start_time)
            duration = 24 * 60 if is_all_day else (data.duration_minutes or 60)

            async def check_conflict_robust(s_dt, d_min):
                e_dt = s_dt.add(minutes=d_min)
                search_start = s_dt.subtract(hours=24)
                search_end = e_dt.add(hours=24)
                events = await self._get_raw_events(search_start, search_end)
                for e in events:
                    if e.get('transparency') == 'transparent': continue
                    if 'date' in e['start']:
                        ev_start_date = pendulum.parse(e['start']['date'])
                        ev_end_date = pendulum.parse(e['end']['date']) 
                        if s_dt < ev_end_date and e_dt > ev_start_date:
                           return f"All day is occupied: {e.get('summary')}"
                    elif 'dateTime' in e['start']:
                        ev_start = pendulum.parse(e['start']['dateTime']).in_timezone(self.user_tz)
                        ev_end = pendulum.parse(e['end']['dateTime']).in_timezone(self.user_tz)
                        if s_dt < ev_end and e_dt > ev_start:
                            return f"Conflict with: {e.get('summary')} ({ev_start.format('HH:mm')}-{ev_end.format('HH:mm')})"
                return None

            conflict_reason = await check_conflict_robust(start_dt, duration)
            actual_start = start_dt
            moved = False

            if conflict_reason:
                if not data.auto_resolve:
                    return json.dumps({
                        "status": "error",
                        "message": f"❌ Conflict: {conflict_reason}. Use find_slots."
                    }, ensure_ascii=False)
                found = False
                offsets = [
                    start_dt.add(days=day_offset) for day_offset in range(1, 31)
                ] if is_all_day else [
                    start_dt.add(minutes=offset) for offset in range(15, 181, 15)
                ]
                for test_start in offsets:
                    if not await check_conflict_robust(test_start, duration):
                        actual_start = test_start
                        found = True
                        moved = True
                        break
                if not found:
                    return f"❌ Could not find a slot. Reason: {conflict_reason}."

            end_dt = actual_start.add(minutes=duration)

            # --- DRY RUN CHECK ---
            if dry_run:
                if is_all_day:
                    moved_note = f" (⚠️ Shifted to {actual_start.format('DD.MM')})" if moved else ""
                    return (
                        f"📅 <b>Event draft</b>\n"
                        f"📝 <b>{data.summary}</b>\n"
                        f"🛑 All day: {actual_start.format('DD.MM')}\n"
                        f"🎨 Category: {data.color_category}{moved_note}"
                    )
                moved_note = f" (⚠️ Shifted to {actual_start.format('HH:mm')})" if moved else ""
                return (
                    f"📅 <b>Event draft</b>\n"
                    f"📝 <b>{data.summary}</b>\n"
                    f"🕒 {actual_start.format('DD.MM HH:mm')} - {end_dt.format('HH:mm')} ({duration} min)\n"
                    f"🎨 Category: {data.color_category}{moved_note}"
                )

            color_id = COLOR_MAP.get(data.color_category.lower(), "7")
            event_body = {
                'summary': data.summary,
                'description': "Created by LifeOS AI",
                'colorId': color_id
            }
            if is_all_day:
                event_body['start'] = {'date': actual_start.format('YYYY-MM-DD')}
                event_body['end'] = {'date': end_dt.format('YYYY-MM-DD')}
            else:
                event_body['start'] = {'dateTime': actual_start.isoformat(), 'timeZone': self.user_tz}
                event_body['end'] = {'dateTime': end_dt.isoformat(), 'timeZone': self.user_tz}
            request = self.service.events().insert(calendarId='primary', body=event_body)
            await self._execute_async(request)

            msg = f"✅ Scheduled: {data.summary} on {actual_start.format('DD.MM')} (all day)" if is_all_day else f"✅ Scheduled: {data.summary} on {actual_start.format('DD.MM HH:mm')}"
            if moved:
                msg += f" (⚠️ Shifted to {actual_start.format('DD.MM')} due to conflict)" if is_all_day else f" (⚠️ Shifted to {actual_start.format('HH:mm')} due to conflict)"

            return msg

        except Exception as e:
            return f"Error create: {e}"

    # --- 4. OTHER TOOLS (UPDATE, DELETE, DENSITY) ---

    async def update_event(self, args: dict, dry_run: bool = False):
        try:
            if not args or not args.get("event_id"):
                return "⚠️ event_id is required. First find the event via list_calendar_events."
            data = UpdateEventSchema(**args)
            # Fetch -> Merge -> Update: start from current event state
            current_event = await self.get_event(data.event_id)
            if not current_event:
                return "Error: event with this ID was not found or is inaccessible."

            event_summary = current_event.get('summary', 'Untitled')

            old_start_raw = current_event.get('start', {}).get('dateTime', current_event.get('start', {}).get('date'))
            old_end_raw = current_event.get('end', {}).get('dateTime', current_event.get('end', {}).get('date'))

            if not old_start_raw or not old_end_raw:
                return "Error: event is missing valid start/end dates."

            old_start_dt = pendulum.parse(old_start_raw).in_timezone(self.user_tz)
            old_end_dt = pendulum.parse(old_end_raw).in_timezone(self.user_tz)
            old_duration = old_end_dt.diff(old_start_dt).in_minutes()

            new_start_dt = old_start_dt
            if data.start_time:
                new_start_dt = self._parse_user_datetime(data.start_time)

            if data.end_time:
                new_end_dt = self._parse_user_datetime(data.end_time)
            elif data.duration_minutes is not None:
                new_end_dt = new_start_dt.add(minutes=data.duration_minutes)
            elif data.start_time:
                new_end_dt = new_start_dt.add(minutes=old_duration)
            else:
                new_end_dt = old_end_dt

            if new_end_dt <= new_start_dt:
                return (
                    f"Error: end time ({new_end_dt.to_iso8601_string()}) "
                    f"cannot be earlier than or equal to start time ({new_start_dt.to_iso8601_string()})."
                )

            if dry_run:
                changes = []
                if data.summary:
                    changes.append(f"📝 Title: {event_summary} -> {data.summary}")
                else:
                    changes.append(f"📝 Event: {event_summary}")

                old_start_str = old_start_dt.format("DD.MM HH:mm")
                new_start_str = new_start_dt.format("DD.MM HH:mm")

                if data.start_time and old_start_str != new_start_str:
                    changes.append(f"⏰ Start: {old_start_str} -> {new_start_str}")

                old_end_str = old_end_dt.format("DD.MM HH:mm")
                new_end_str = new_end_dt.format("DD.MM HH:mm")

                if new_end_dt and old_end_dt and old_end_str != new_end_str:
                    changes.append(f"⏰ End: {old_end_str} -> {new_end_str}")
                if data.duration_minutes is not None and old_duration is not None and old_duration != data.duration_minutes:
                    changes.append(f"⏱ Duration: {old_duration} min -> {data.duration_minutes} min")

                if data.color_category:
                    changes.append(f"🎨 Category -> {data.color_category}")

                if len(changes) == 1:
                    changes.append("ℹ️ No changes detected")

                return f"✏️ <b>Event edit preview</b>\n" + "\n".join(changes)

            patch_body = {}
            if data.summary: patch_body['summary'] = data.summary
            if data.color_category: patch_body['colorId'] = COLOR_MAP.get(data.color_category.lower(), "7")

            has_time_update = any([
                data.start_time is not None,
                data.end_time is not None,
                data.duration_minutes is not None,
            ])

            if has_time_update:
                is_all_day_current = 'date' in current_event.get('start', {}) and 'date' in current_event.get('end', {})
                start_is_date_only = data.start_time is not None and self._is_date_only(data.start_time)
                end_is_date_only = data.end_time is not None and self._is_date_only(data.end_time)
                use_all_day = is_all_day_current and (data.start_time is None or start_is_date_only) and (data.end_time is None or end_is_date_only)

                if use_all_day:
                    patch_body['start'] = {'date': new_start_dt.format('YYYY-MM-DD')}
                    patch_body['end'] = {'date': new_end_dt.format('YYYY-MM-DD')}
                else:
                    patch_body['start'] = {'dateTime': new_start_dt.isoformat(), 'timeZone': self.user_tz}
                    patch_body['end'] = {'dateTime': new_end_dt.isoformat(), 'timeZone': self.user_tz}

            if not patch_body:
                return "ℹ️ No updates provided."

            request = self.service.events().patch(calendarId='primary', eventId=data.event_id, body=patch_body)
            await self._execute_async(request)
            return f"✅ Event '{event_summary}' updated"
        except Exception as e:
            return f"Error update: {e}"

    async def delete_event(self, args: dict, dry_run: bool = False):
        try:
            data = DeleteEventSchema(**args)
            if dry_run:
                try:
                    get_request = self.service.events().get(calendarId='primary', eventId=data.event_id)
                    event = await self._execute_async(get_request)
                    summary = event.get('summary', 'Untitled')
                    start = event.get('start', {}).get('dateTime', event.get('start', {}).get('date', '???'))
                    try:
                        dt = pendulum.parse(start).in_timezone(self.user_tz)
                        time_str = dt.format("DD.MM HH:mm")
                    except:
                        time_str = start
                    return (
                        f"🗑️ <b>Event deletion preview</b>\n"
                        f"📌 <b>{summary}</b>\n"
                        f"📅 {time_str}\n\n"
                        f"⚠️ This action is irreversible."
                    )
                except Exception:
                    return f"🗑️ <b>Event deletion preview</b>\nID: {data.event_id}\n⚠️ (Event not found, possibly already deleted)"
            request = self.service.events().delete(calendarId='primary', eventId=data.event_id)
            await self._execute_async(request)
            return "✅ Event deleted."
        except Exception as e:
            return f"Error delete: {e}"

    async def get_week_density(self, start_date_str: str) -> str:
        try:
            start_dt = pendulum.parse(start_date_str, tz=self.user_tz)
            end_dt = start_dt.add(days=7)
            events = await self._get_raw_events(start_dt, end_dt)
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

    # --- 5. BULK OPERATIONS (BATCH, SHIFT, RESOLVE) ---

    async def batch_update_events(self, args: dict) -> str:
        try:
            data = BatchScheduleSchema(**args)
            if not data.moves: return "⚠️ Update list is empty."

            results = []
            def callback(request_id, response, exception):
                if exception: results.append(f"Err: {exception}")
                else: results.append("OK")

            batch = self.service.new_batch_http_request(callback=callback)
            for move in data.moves:
                patch_body = {'start': {'dateTime': move['new_start_time'], 'timeZone': self.user_tz}}
                if 'new_end_time' in move:
                    patch_body['end'] = {'dateTime': move['new_end_time'], 'timeZone': self.user_tz}
                batch.add(self.service.events().patch(calendarId='primary', eventId=move['event_id'], body=patch_body))

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, batch.execute)
            return f"✅ Successfully updated {len(results)} events."
        except Exception as e:
            return f"Batch Error: {e}"

    async def shift_day_tool(self, args: dict) -> str:
        try:
            data = ShiftDaySchema(**args)
            source_dt = pendulum.parse(data.source_date, tz=self.user_tz)
            target_dt = pendulum.parse(data.target_date, tz=self.user_tz)
            
            diff_days = target_dt.diff(source_dt).in_days()
            if target_dt < source_dt: diff_days = -diff_days
            
            start_range = source_dt.start_of('day')
            end_range = source_dt.end_of('day')
            events = await self._get_raw_events(start_range, end_range)
            
            if not events: return "🤷‍♂️ No events to shift."

            batch = self.service.new_batch_http_request()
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
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, batch.execute)
                return f"✅ Shifted {count} events."
            return "No events found."
        except Exception as e:
            return f"Shift Error: {e}"

    async def resolve_overlaps(self, args: dict) -> str:
        try:
            data = OptimizeScheduleSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            fetch_start = target_date.start_of('day').subtract(hours=24)
            fetch_end = target_date.end_of('day').add(hours=24)
            
            events = await self._get_raw_events(fetch_start, fetch_end)
            day_events = []
            start_of_day = target_date.start_of('day')
            end_of_day = target_date.end_of('day')

            for e in events:
                if 'dateTime' not in e['start']: continue
                s = pendulum.parse(e['start']['dateTime'])
                e_tm = pendulum.parse(e['end']['dateTime'])
                if s < end_of_day and e_tm > start_of_day:
                    day_events.append(e)

            if not day_events: return "No events to optimize."

            moves = []
            sorted_events = sorted(day_events, key=lambda x: x['start']['dateTime'])
            first_end = pendulum.parse(sorted_events[0]['end']['dateTime'])
            current_pointer = first_end.add(minutes=data.buffer_minutes)

            for i in range(1, len(sorted_events)):
                event = sorted_events[i]
                ev_start = pendulum.parse(event['start']['dateTime'])
                ev_end = pendulum.parse(event['end']['dateTime'])
                duration = ev_end.diff(ev_start).in_minutes()
                
                if ev_start < current_pointer:
                    new_start = current_pointer
                    new_end = new_start.add(minutes=duration)
                    moves.append({
                        "event_id": event['id'],
                        "new_start_time": new_start.isoformat(),
                        "new_end_time": new_end.isoformat()
                    })
                    current_pointer = new_end.add(minutes=data.buffer_minutes)
                else:
                    current_pointer = ev_end.add(minutes=data.buffer_minutes)

            if not moves: return "✅ Schedule has no overlaps."
            return await self.batch_update_events({"moves": moves})

        except Exception as e:
            return f"Error optimizing: {e}"

# ==========================================
# GOOGLE TASKS MANAGER
# ==========================================

class GoogleTasksManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(GoogleTasksManager, cls).__new__(cls)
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
            
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self._refresh_credentials()
            
        self._initialized = True

    def _refresh_credentials(self) -> None:
        self.creds = GoogleAuthService.get_credentials()

        if self.creds:
            self.service = build('tasks', 'v1', credentials=self.creds)
        else:
            self.service = MagicMock()

    async def _execute_async(self, request):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, request.execute)

    def _parse_datetime(self, time_str: str) -> str:
        """Parse datetime string into RFC3339 format using user timezone."""
        try:
            # Try full ISO first
            dt = pendulum.parse(time_str, tz=self.user_tz)
            # Google Tasks API expects RFC3339 (e.g., 2024-01-30T15:00:00Z)
            return dt.to_rfc3339_string()
        except Exception:
            # Fallback: date-only input -> use 12:00 local time
            dt = pendulum.parse(time_str, tz=self.user_tz).start_of('day').add(hours=12)
            return dt.to_rfc3339_string()

    async def _get_task_list_id(self, list_name: Optional[str] = None) -> str:
        if not list_name: return "@default"
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            for tl in result.get('items', []):
                if tl.get('title', '').lower() == list_name.lower():
                    return tl['id']
        except Exception:
            pass
        return "@default"

    async def list_task_lists(self) -> str:
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            lists = result.get('items', [])
            if not lists: return "📋 No task lists found."
            report = "📋 <b>Task lists:</b>\n"
            for tl in lists:
                report += f"• {tl.get('title', 'Untitled')} [ID: {tl['id'][-8:]}]\n"
            return report
        except Exception as e:
            return f"Error loading task lists: {e}"

    async def list_tasks(self, args: dict) -> str:
        try:
            data = ListTasksSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=data.show_completed,
                showHidden=data.show_completed
            )
            result = await self._execute_async(request)
            tasks = result.get('items', [])

            if not tasks:
                return "📝 No active tasks. All done! 🎉"

            # --- Build parent → children map for tree view ---
            children: dict[str, list] = {}
            roots: list = []
            for task in tasks:
                parent_id = task.get('parent')
                if parent_id:
                    children.setdefault(parent_id, []).append(task)
                else:
                    roots.append(task)

            now = pendulum.now(tz=self.user_tz)

            def _due_str(task: dict) -> str:
                due = task.get('due')
                if not due:
                    return ""
                due_date = pendulum.parse(due)
                if due_date < now.start_of('day'):
                    return f" ⚠️ <b>Overdue:</b> {due_date.format('DD.MM')}"
                if due_date.is_same_day(now):
                    return " 🔥 <b>Today!</b>"
                return f" 📅 Due {due_date.format('DD.MM')}"

            def _format_task(task: dict, indent: int = 0) -> str:
                status_icon = "✅" if task.get('status') == 'completed' else "⬜"
                title = task.get('title', 'Untitled')
                task_id = task.get('id', '')
                due = _due_str(task)

                notes = task.get('notes', '')
                pad = "   " * (indent + 1)
                notes_str = (
                    f"\n{pad}💬 {notes[:60]}…" if notes and len(notes) > 60
                    else (f"\n{pad}💬 {notes}" if notes else "")
                )

                sub_list = children.get(task_id, [])
                subtask_badge = (
                    f" [{len(sub_list)} subtask{'s' if len(sub_list) != 1 else ''}]"
                    if sub_list else ""
                )

                prefix = "   " * indent + ("└─ " if indent > 0 else "")
                line = (
                    f"{prefix}[ID: {task_id}] {status_icon} "
                    f"<b>{title}</b>{subtask_badge}{due}{notes_str}\n"
                )

                for sub in sub_list:
                    line += _format_task(sub, indent + 1)

                return line + "\n" if indent == 0 else line

            report = "📝 <b>Tasks:</b>\n\n"
            for root in roots:
                report += _format_task(root, indent=0)

            return report.strip()
        except Exception as e:
            return f"Error loading tasks: {e}"

    async def create_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = CreateTaskSchema(**args)
            
            # --- DRY RUN (PREVIEW) ---
            if dry_run:
                due_info = ""
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    due_info = f"\n⏰ Time: {dt.format('DD.MM HH:mm')}"
                else:
                    due_info = "\n⏰ Time: not set"
                
                # Keep notes segment outside f-string expression to avoid SyntaxError
                notes_info = f"\n💬 {data.notes}" if data.notes else ""
                
                return (
                    f"📝 <b>Task draft</b>\n"
                    f"📌 <b>{data.title}</b>"
                    f"{due_info}"
                    f"{notes_info}"
                )
            
            # --- REAL EXECUTION ---
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # Duplicate title check (preserve existing behavior)
            existing_request = self.service.tasks().list(tasklist=task_list_id, showCompleted=False, showHidden=False)
            existing_result = await self._execute_async(existing_request)
            existing_tasks = existing_result.get('items', [])
            
            new_title_lower = data.title.lower().strip()
            for task in existing_tasks:
                existing_title = task.get('title', '').lower().strip()
                if existing_title == new_title_lower:
                    return f"⚠️ Task '<b>{task.get('title')}</b>' already exists."
            
            task_body = {'title': data.title}
            if data.notes: task_body['notes'] = data.notes
            
            # Handle exact due datetime
            if data.due_datetime:
                task_body['due'] = self._parse_datetime(data.due_datetime)
            
            request = self.service.tasks().insert(tasklist=task_list_id, body=task_body)
            await self._execute_async(request)
            
            due_str = ""
            if data.due_datetime:
                dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                due_str = f" (⏰ {dt.format('DD.MM HH:mm')})"
                
            return f"✅ <b>Task created:</b> {data.title}{due_str}"
        except Exception as e:
            return f"Error creating task: {e}"

    async def update_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = UpdateTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            
            # Load current task
            get_request = self.service.tasks().get(tasklist=task_list_id, task=data.task_id)
            current_task = await self._execute_async(get_request)
            old_title = current_task.get('title', 'Untitled')

            # --- DRY RUN (PREVIEW) ---
            if dry_run:
                changes = []
                changes.append(f"📌 Task: {old_title}")
                if data.title: changes.append(f"✏️ Title -> {data.title}")
                if data.notes: changes.append("📝 Notes updated")
                if data.due_datetime:
                     dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                     changes.append(f"⏰ Time -> {dt.format('DD.MM HH:mm')}")
                if data.completed is not None:
                    changes.append("✅ Status: Completed" if data.completed else "⬜ Status: In progress")
                
                return f"✏️ <b>Task update preview</b>\n" + "\n".join(changes)

            # --- REAL EXECUTION ---
            if data.title: current_task['title'] = data.title
            if data.notes is not None: current_task['notes'] = data.notes
            
            # Handle exact due datetime
            if data.due_datetime:
                current_task['due'] = self._parse_datetime(data.due_datetime)
                
            if data.completed is not None:
                current_task['status'] = 'completed' if data.completed else 'needsAction'
                if data.completed: current_task['completed'] = pendulum.now().to_rfc3339_string()
                else: current_task.pop('completed', None)
            
            update_request = self.service.tasks().update(tasklist=task_list_id, task=data.task_id, body=current_task)
            await self._execute_async(update_request)
            
            if data.completed: return f"✅ Task '{old_title}' marked as completed!"
            return f"✅ Task '{old_title}' updated."
        except Exception as e:
            return f"Error updating task: {e}"

    async def delete_task(self, args: dict) -> str:
        try:
            data = DeleteTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            request = self.service.tasks().delete(tasklist=task_list_id, task=data.task_id)
            await self._execute_async(request)
            return "✅ Task deleted."
        except Exception as e:
            return f"Error deleting task: {e}"

    async def complete_task(self, args: dict) -> str:
        args['completed'] = True
        return await self.update_task(args)

    # --- SUBTASK OPERATIONS ---

    async def create_subtask(self, args: dict, dry_run: bool = False) -> str:
        """Create a subtask under an existing parent task."""
        try:
            data = CreateSubtaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fetch parent info for context (used both in dry-run and error checking)
            try:
                parent_req = self.service.tasks().get(
                    tasklist=task_list_id, task=data.parent_task_id
                )
                parent_task = await self._execute_async(parent_req)
                parent_title = parent_task.get('title', 'Unknown task')
            except Exception:
                parent_title = f"[{data.parent_task_id[-8:]}]"

            if dry_run:
                due_info = ""
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    due_info = f"\n⏰ Time: {dt.format('DD.MM HH:mm')}"
                else:
                    due_info = "\n⏰ Time: not set"
                notes_info = f"\n💬 {data.notes}" if data.notes else ""
                return (
                    f"📝 <b>Subtask draft</b>\n"
                    f"📌 <b>{data.title}</b>\n"
                    f"↳ Under: {parent_title}"
                    f"{due_info}"
                    f"{notes_info}"
                )

            task_body: dict = {'title': data.title}
            if data.notes:
                task_body['notes'] = data.notes
            if data.due_datetime:
                task_body['due'] = self._parse_datetime(data.due_datetime)

            request = self.service.tasks().insert(
                tasklist=task_list_id,
                parent=data.parent_task_id,
                body=task_body,
            )
            await self._execute_async(request)

            due_str = ""
            if data.due_datetime:
                dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                due_str = f" (⏰ {dt.format('DD.MM HH:mm')})"

            return (
                f"✅ <b>Subtask created:</b> {data.title}{due_str}\n"
                f"↳ Under: {parent_title}"
            )
        except Exception as e:
            return f"Error creating subtask: {e}"

    async def list_subtasks(self, args: dict) -> str:
        """List all subtasks of a specific parent task."""
        try:
            data = ListSubtasksSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fetch parent task for title
            try:
                parent_req = self.service.tasks().get(
                    tasklist=task_list_id, task=data.parent_task_id
                )
                parent_task = await self._execute_async(parent_req)
                parent_title = parent_task.get('title', 'Unknown task')
            except Exception:
                parent_title = f"[{data.parent_task_id[-8:]}]"

            # Fetch all tasks and filter by parent
            request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=True,
                showHidden=True,
            )
            result = await self._execute_async(request)
            all_tasks = result.get('items', [])

            subtasks = [t for t in all_tasks if t.get('parent') == data.parent_task_id]

            if not subtasks:
                return f"📝 No subtasks found under <b>{parent_title}</b>."

            now = pendulum.now(tz=self.user_tz)
            report = f"📝 <b>Subtasks of:</b> {parent_title}\n\n"
            for task in subtasks:
                status_icon = "✅" if task.get('status') == 'completed' else "⬜"
                title = task.get('title', 'Untitled')
                task_id = task.get('id', '')

                due = task.get('due')
                due_str = ""
                if due:
                    due_date = pendulum.parse(due)
                    if due_date < now.start_of('day'):
                        due_str = f" ⚠️ Overdue: {due_date.format('DD.MM')}"
                    elif due_date.is_same_day(now):
                        due_str = " 🔥 Today!"
                    else:
                        due_str = f" 📅 {due_date.format('DD.MM')}"

                notes = task.get('notes', '')
                notes_str = (
                    f"\n   💬 {notes[:60]}…" if notes and len(notes) > 60
                    else (f"\n   💬 {notes}" if notes else "")
                )
                report += f"└─ [ID: {task_id}] {status_icon} <b>{title}</b>{due_str}{notes_str}\n"

            return report.strip()
        except Exception as e:
            return f"Error listing subtasks: {e}"

    async def move_task(self, args: dict, dry_run: bool = False) -> str:
        """Move a task: make it a subtask of another task, or promote it to top-level."""
        try:
            data = MoveTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fetch task being moved
            try:
                task_req = self.service.tasks().get(
                    tasklist=task_list_id, task=data.task_id
                )
                task = await self._execute_async(task_req)
                task_title = task.get('title', 'Unknown task')
            except Exception:
                task_title = f"[{data.task_id[-8:]}]"

            # Fetch new parent info (if provided)
            parent_title: Optional[str] = None
            if data.parent_task_id:
                try:
                    parent_req = self.service.tasks().get(
                        tasklist=task_list_id, task=data.parent_task_id
                    )
                    parent_task = await self._execute_async(parent_req)
                    parent_title = parent_task.get('title', 'Unknown task')
                except Exception:
                    parent_title = f"[{data.parent_task_id[-8:]}]"

            if dry_run:
                if data.parent_task_id:
                    return (
                        f"🔀 <b>Move task preview</b>\n"
                        f"📌 <b>{task_title}</b>\n"
                        f"↳ Becomes subtask of: <b>{parent_title}</b>"
                    )
                else:
                    return (
                        f"🔀 <b>Move task preview</b>\n"
                        f"📌 <b>{task_title}</b>\n"
                        f"↑ Promoted to top-level task"
                    )

            move_kwargs: dict = {'tasklist': task_list_id, 'task': data.task_id}
            if data.parent_task_id:
                move_kwargs['parent'] = data.parent_task_id

            request = self.service.tasks().move(**move_kwargs)
            await self._execute_async(request)

            if data.parent_task_id:
                return (
                    f"✅ <b>Task moved:</b> {task_title}\n"
                    f"↳ Now subtask of: {parent_title}"
                )
            return f"✅ <b>Task promoted:</b> {task_title} is now a top-level task."
        except Exception as e:
            return f"Error moving task: {e}"
async def list_calendar_events_tool(args): return await GoogleCalendarManager().list_events(args.get('date'), args.get('days', 7))
async def create_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().create_event(args, **kwargs)
async def find_calendar_slots_tool(args): return await GoogleCalendarManager().find_slots(args)
async def get_calendar_density_tool(args): return await GoogleCalendarManager().get_week_density(args.get('date'))
async def update_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().update_event(args, **kwargs)
async def delete_calendar_event_tool(args, **kwargs): return await GoogleCalendarManager().delete_event(args, **kwargs)
async def batch_update_schedule_tool(args): return await GoogleCalendarManager().batch_update_events(args)
async def shift_day_schedule_tool(args): return await GoogleCalendarManager().shift_day_tool(args)
async def resolve_overlaps_tool(args): return await GoogleCalendarManager().resolve_overlaps(args)

async def list_tasks_tool(args): return await GoogleTasksManager().list_tasks(args)

# 👇 Fixed: added **kwargs to support dry_run
async def create_task_tool(args, **kwargs): return await GoogleTasksManager().create_task(args, **kwargs)
async def update_task_tool(args, **kwargs): return await GoogleTasksManager().update_task(args, **kwargs)
async def delete_task_tool(args, **kwargs): return await GoogleTasksManager().delete_task(args, **kwargs)

async def complete_task_tool(args): return await GoogleTasksManager().complete_task(args)
async def list_task_lists_tool(args): return await GoogleTasksManager().list_task_lists()

# --- Subtask wrappers ---
async def create_subtask_tool(args, **kwargs): return await GoogleTasksManager().create_subtask(args, **kwargs)
async def list_subtasks_tool(args): return await GoogleTasksManager().list_subtasks(args)
async def move_task_tool(args, **kwargs): return await GoogleTasksManager().move_task(args, **kwargs)