"""
GoogleCalendarManager — all Google Calendar API operations.

Single responsibility: manage calendar events (CRUD, slot search,
bulk operations). Formatting and schemas are kept in sibling modules.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Dict, List, Optional

import pendulum
from loguru import logger

from src.tools.calendar._base import BaseGoogleManager
from src.tools.calendar._formatting import format_event_line
from src.tools.calendar._schemas import (
    BatchScheduleSchema,
    CalendarEventSchema,
    COLOR_MAP,
    DeleteEventSchema,
    FindSlotsSchema,
    OptimizeScheduleSchema,
    ShiftDaySchema,
    UpdateEventSchema,
)


class GoogleCalendarManager(BaseGoogleManager):
    """
    Manages Google Calendar events.

    Operations:
    - list_events / get_compact_events  — read
    - find_slots                        — availability search
    - create_event / update_event / delete_event — CRUD
    - get_week_density                  — analytics
    - batch_update_events / shift_day_tool / resolve_overlaps — bulk ops
    """

    _service_name = "calendar"
    _service_version = "v3"

    def __init__(self) -> None:
        self._init_base()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _get_raw_events(
        self,
        start_dt: pendulum.DateTime,
        end_dt: pendulum.DateTime,
    ) -> List[Dict]:
        """Fetch raw event list from the Google Calendar API."""
        try:
            request = self.service.events().list(
                calendarId="primary",
                timeMin=start_dt.isoformat(),
                timeMax=end_dt.isoformat(),
                singleEvents=True,
                orderBy="startTime",
            )
            result = await self._execute_async(request)
            return result.get("items", [])
        except Exception as exc:
            logger.error(f"Google Calendar API error: {exc}")
            return []

    async def get_event(self, event_id: str) -> Optional[Dict]:
        """Fetch full event details by ID."""
        try:
            request = self.service.events().get(
                calendarId="primary", eventId=event_id
            )
            return await self._execute_async(request)
        except Exception as exc:
            logger.error(f"Error fetching event {event_id}: {exc}")
            return None

    def _parse_user_datetime(self, time_str: str) -> pendulum.DateTime:
        """
        Parse an LLM-supplied datetime string into a pendulum DateTime
        in the user's timezone.

        Handles edge cases:
        - ``"2026-02-25T13:30:00Z+07:00"`` — strips the embedded ``Z``
        - Strings without an explicit offset — assumes ``user_tz``
        """
        # Strip embedded Z before an explicit offset (LLM artifact)
        clean = re.sub(r"Z([+-]\d{2}:\d{2})$", r"\1", time_str.strip())
        # Strip a standalone trailing Z (plain UTC notation)
        clean = clean.rstrip("Z")
        has_explicit_offset = "+" in clean[10:] or clean[10:].count("-") > 0
        if has_explicit_offset:
            return pendulum.parse(clean).in_timezone(self.user_tz)
        return pendulum.parse(clean, tz=self.user_tz)

    @staticmethod
    def _is_date_only(time_str: str) -> bool:
        """Return True if *time_str* represents a date without a time component."""
        value = (time_str or "").strip()
        return "T" not in value and " " not in value

    async def _check_conflict(
        self,
        start_dt: pendulum.DateTime,
        duration_minutes: int,
    ) -> Optional[str]:
        """
        Check whether the given slot conflicts with any existing calendar event.

        Returns a descriptive message string on conflict, or ``None`` if free.
        """
        end_dt = start_dt.add(minutes=duration_minutes)
        events = await self._get_raw_events(
            start_dt.subtract(hours=24), end_dt.add(hours=24)
        )
        for e in events:
            if e.get("transparency") == "transparent":
                continue
            if "date" in e["start"]:
                ev_s = pendulum.parse(e["start"]["date"])
                ev_e = pendulum.parse(e["end"]["date"])
                if start_dt < ev_e and end_dt > ev_s:
                    return f"All day is occupied: {e.get('summary')}"
            elif "dateTime" in e["start"]:
                ev_s = pendulum.parse(e["start"]["dateTime"]).in_timezone(self.user_tz)
                ev_e = pendulum.parse(e["end"]["dateTime"]).in_timezone(self.user_tz)
                if start_dt < ev_e and end_dt > ev_s:
                    return (
                        f"Conflict with: {e.get('summary')} "
                        f"({ev_s.format('HH:mm')}-{ev_e.format('HH:mm')})"
                    )
        return None

    # ------------------------------------------------------------------
    # 1. List events
    # ------------------------------------------------------------------

    async def list_events(self, date_str: str, days: int = 1) -> str:
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg

            now = pendulum.now(tz=self.user_tz)
            target_start = pendulum.parse(date_str, tz=self.user_tz).start_of("day")
            fetch_start = target_start.subtract(hours=24)
            fetch_end = target_start.add(days=days).end_of("day")

            events = await self._get_raw_events(fetch_start, fetch_end)
            if not events:
                return f"🗓 Calendar is empty from {date_str}."

            range_start_ts = target_start.timestamp()
            range_end_ts = fetch_end.timestamp()

            # Filter events that overlap the requested range
            visible = []
            for event in events:
                start_key = "dateTime" if "dateTime" in event["start"] else "date"
                end_key = "dateTime" if "dateTime" in event["end"] else "date"
                ev_s = pendulum.parse(event["start"][start_key]).timestamp()
                ev_e = pendulum.parse(event["end"][end_key]).timestamp()
                if ev_e > range_start_ts and ev_s < range_end_ts:
                    visible.append(event)

            report = f"📅 EVENT LIST (⏰ Now: {now.format('HH:mm')}):\n"
            current_day = ""
            for event in visible:
                day_str, line = format_event_line(event, self.user_tz, now)
                if day_str != current_day:
                    report += f"\n=== {day_str} ===\n"
                    current_day = day_str
                report += line

            return report
        except Exception as exc:
            return f"Error listing events: {exc}"

    # ------------------------------------------------------------------
    # 1.5 Compact list (token-saving view)
    # ------------------------------------------------------------------

    async def get_compact_events(
        self, date: str, days: int = 2, max_events: int = 15
    ) -> str:
        """
        Compact calendar view to save LLM context tokens.
        Format: ``HH:MM-HH:MM Title`` — no IDs, icons, or status marks.
        """
        try:
            auth_msg = self._auth_required_message()
            if auth_msg:
                return auth_msg

            start = pendulum.parse(date, tz=self.user_tz).start_of("day")
            end = start.add(days=days).end_of("day")
            events = await self._get_raw_events(start, end)
            if not events:
                return "No events."

            now = pendulum.now(self.user_tz)
            lines: List[str] = []
            current_day: Optional[str] = None
            event_count = 0

            for event in events:
                if event_count >= max_events:
                    remaining = len(events) - max_events
                    lines.append(f"... and {remaining} more events")
                    break

                summary = event.get("summary", "Untitled")[:30]

                if "date" in event["start"]:
                    day_str = pendulum.parse(event["start"]["date"]).format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    lines.append(f"  🔸 All day: {summary}")
                else:
                    start_dt = (
                        pendulum.parse(event["start"]["dateTime"]).in_timezone(self.user_tz)
                    )
                    end_dt = (
                        pendulum.parse(event["end"]["dateTime"]).in_timezone(self.user_tz)
                    )
                    day_str = start_dt.format("DD.MM")
                    if day_str != current_day:
                        lines.append(f"\n📅 {day_str}:")
                        current_day = day_str
                    marker = "▶️" if start_dt <= now <= end_dt else "  "
                    time_range = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"
                    lines.append(f"{marker}{time_range} {summary}")

                event_count += 1

            return "\n".join(lines)
        except Exception as exc:
            return f"Error: {exc}"

    # ------------------------------------------------------------------
    # 2. Find free slots
    # ------------------------------------------------------------------

    async def find_slots(self, args: dict) -> str:
        try:
            data = FindSlotsSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            day_start = target_date.start_of("day")
            day_end = target_date.end_of("day").subtract(hours=1)

            events = await self._get_raw_events(
                day_start.subtract(hours=24), day_end.add(hours=24)
            )

            MANDATORY_BUFFER = 15
            current_pointer = day_start.add(hours=7)

            def is_in_part(dt: pendulum.DateTime) -> bool:
                h = dt.hour
                if data.part_of_day == "morning":
                    return 6 <= h < 12
                if data.part_of_day == "afternoon":
                    return 12 <= h < 18
                if data.part_of_day == "evening":
                    return 18 <= h < 23
                return True

            blocking: List[tuple] = []
            for event in events:
                if event.get("transparency") == "transparent":
                    continue
                if "date" in event["start"]:
                    ev_s = pendulum.parse(event["start"]["date"])
                    ev_e = pendulum.parse(event["end"]["date"])
                    if ev_s <= day_end and ev_e > day_start:
                        return (
                            f"❌ Full day {data.date} is occupied by event: "
                            f"'{event.get('summary')}'"
                        )
                elif "dateTime" in event["start"]:
                    s = pendulum.parse(event["start"]["dateTime"]).in_timezone(self.user_tz)
                    e = pendulum.parse(event["end"]["dateTime"]).in_timezone(self.user_tz)
                    if s < day_end and e > day_start:
                        blocking.append((s, e))

            blocking.sort(key=lambda x: x[0])
            available_slots: List[str] = []

            for start_blk, end_blk in blocking:
                if current_pointer >= start_blk and current_pointer < end_blk:
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)
                    continue
                if start_blk > current_pointer:
                    gap = start_blk.diff(current_pointer).in_minutes()
                    if (
                        gap >= data.duration_minutes + MANDATORY_BUFFER
                        and is_in_part(current_pointer)
                    ):
                        slot_end = current_pointer.add(minutes=data.duration_minutes)
                        available_slots.append(
                            f"{current_pointer.format('HH:mm')} - {slot_end.format('HH:mm')}"
                        )
                    current_pointer = end_blk.add(minutes=MANDATORY_BUFFER)

            final_gap = day_end.diff(current_pointer).in_minutes()
            if final_gap >= data.duration_minutes and is_in_part(current_pointer):
                slot_end = current_pointer.add(minutes=data.duration_minutes)
                available_slots.append(
                    f"{current_pointer.format('HH:mm')} - {slot_end.format('HH:mm')}"
                )

            if not available_slots:
                return f"❌ No available slot on {data.date}."

            slots_str = "\n".join(f"• {s}" for s in available_slots[:5])
            return f"✅ SLOTS ({data.date}):\n{slots_str}"
        except Exception as exc:
            return f"Error finding slots: {exc}"

    # ------------------------------------------------------------------
    # 3. Create event
    # ------------------------------------------------------------------

    async def create_event(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = CalendarEventSchema(**args)
            is_all_day = self._is_date_only(data.start_time)
            start_dt = self._parse_user_datetime(data.start_time)
            duration = 24 * 60 if is_all_day else (data.duration_minutes or 60)

            conflict_reason = await self._check_conflict(start_dt, duration)
            actual_start = start_dt
            moved = False

            if conflict_reason:
                if not data.auto_resolve:
                    return json.dumps(
                        {
                            "status": "error",
                            "message": f"❌ Conflict: {conflict_reason}. Use find_slots.",
                        },
                        ensure_ascii=False,
                    )
                # Try alternative slots
                offsets = (
                    [start_dt.add(days=d) for d in range(1, 31)]
                    if is_all_day
                    else [start_dt.add(minutes=m) for m in range(15, 181, 15)]
                )
                for candidate in offsets:
                    if not await self._check_conflict(candidate, duration):
                        actual_start = candidate
                        moved = True
                        break
                else:
                    return f"❌ Could not find a slot. Reason: {conflict_reason}."

            end_dt = actual_start.add(minutes=duration)

            if dry_run:
                return self._format_event_draft(
                    data, actual_start, end_dt, duration, moved, is_all_day
                )

            color_id = COLOR_MAP.get(data.color_category.lower(), "7")
            event_body: dict = {
                "summary": data.summary,
                "description": "Created by LifeOS AI",
                "colorId": color_id,
            }
            if is_all_day:
                event_body["start"] = {"date": actual_start.format("YYYY-MM-DD")}
                event_body["end"] = {"date": end_dt.format("YYYY-MM-DD")}
            else:
                event_body["start"] = {
                    "dateTime": actual_start.isoformat(),
                    "timeZone": self.user_tz,
                }
                event_body["end"] = {
                    "dateTime": end_dt.isoformat(),
                    "timeZone": self.user_tz,
                }

            request = self.service.events().insert(
                calendarId="primary", body=event_body
            )
            await self._execute_async(request)

            msg = (
                f"✅ Scheduled: {data.summary} on {actual_start.format('DD.MM')} (all day)"
                if is_all_day
                else f"✅ Scheduled: {data.summary} on {actual_start.format('DD.MM HH:mm')}"
            )
            if moved:
                msg += (
                    f" (⚠️ Shifted to {actual_start.format('DD.MM')} due to conflict)"
                    if is_all_day
                    else f" (⚠️ Shifted to {actual_start.format('HH:mm')} due to conflict)"
                )
            return msg
        except Exception as exc:
            return f"Error create: {exc}"

    def _format_event_draft(
        self,
        data: CalendarEventSchema,
        actual_start: pendulum.DateTime,
        end_dt: pendulum.DateTime,
        duration: int,
        moved: bool,
        is_all_day: bool,
    ) -> str:
        if is_all_day:
            moved_note = (
                f" (⚠️ Shifted to {actual_start.format('DD.MM')})" if moved else ""
            )
            return (
                f"📅 <b>Event draft</b>\n"
                f"📝 <b>{data.summary}</b>\n"
                f"🛑 All day: {actual_start.format('DD.MM')}\n"
                f"🎨 Category: {data.color_category}{moved_note}"
            )
        moved_note = (
            f" (⚠️ Shifted to {actual_start.format('HH:mm')})" if moved else ""
        )
        return (
            f"📅 <b>Event draft</b>\n"
            f"📝 <b>{data.summary}</b>\n"
            f"🕒 {actual_start.format('DD.MM HH:mm')} - "
            f"{end_dt.format('HH:mm')} ({duration} min)\n"
            f"🎨 Category: {data.color_category}{moved_note}"
        )

    # ------------------------------------------------------------------
    # 4. Update event
    # ------------------------------------------------------------------

    async def update_event(self, args: dict, dry_run: bool = False) -> str:
        try:
            if not args or not args.get("event_id"):
                return "⚠️ event_id is required. First find the event via list_calendar_events."

            data = UpdateEventSchema(**args)
            current_event = await self.get_event(data.event_id)
            if not current_event:
                return "Error: event with this ID was not found or is inaccessible."

            event_summary = current_event.get("summary", "Untitled")
            old_start_raw = current_event.get("start", {}).get(
                "dateTime", current_event.get("start", {}).get("date")
            )
            old_end_raw = current_event.get("end", {}).get(
                "dateTime", current_event.get("end", {}).get("date")
            )
            if not old_start_raw or not old_end_raw:
                return "Error: event is missing valid start/end dates."

            old_start_dt = pendulum.parse(old_start_raw).in_timezone(self.user_tz)
            old_end_dt = pendulum.parse(old_end_raw).in_timezone(self.user_tz)
            old_duration = old_end_dt.diff(old_start_dt).in_minutes()

            new_start_dt = (
                self._parse_user_datetime(data.start_time)
                if data.start_time
                else old_start_dt
            )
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
                    f"cannot be earlier than or equal to "
                    f"start time ({new_start_dt.to_iso8601_string()})."
                )

            if dry_run:
                return self._format_update_draft(
                    data, event_summary,
                    old_start_dt, new_start_dt,
                    old_end_dt, new_end_dt,
                    old_duration,
                )

            patch_body: dict = {}
            if data.summary:
                patch_body["summary"] = data.summary
            if data.color_category:
                patch_body["colorId"] = COLOR_MAP.get(data.color_category.lower(), "7")

            has_time_update = any(
                v is not None for v in [data.start_time, data.end_time, data.duration_minutes]
            )
            if has_time_update:
                is_all_day_current = "date" in current_event.get("start", {})
                start_date_only = (
                    data.start_time is not None and self._is_date_only(data.start_time)
                )
                end_date_only = (
                    data.end_time is not None and self._is_date_only(data.end_time)
                )
                use_all_day = is_all_day_current and (
                    data.start_time is None or start_date_only
                ) and (data.end_time is None or end_date_only)

                if use_all_day:
                    patch_body["start"] = {"date": new_start_dt.format("YYYY-MM-DD")}
                    patch_body["end"] = {"date": new_end_dt.format("YYYY-MM-DD")}
                else:
                    patch_body["start"] = {
                        "dateTime": new_start_dt.isoformat(),
                        "timeZone": self.user_tz,
                    }
                    patch_body["end"] = {
                        "dateTime": new_end_dt.isoformat(),
                        "timeZone": self.user_tz,
                    }

            if not patch_body:
                return "ℹ️ No updates provided."

            request = self.service.events().patch(
                calendarId="primary", eventId=data.event_id, body=patch_body
            )
            await self._execute_async(request)
            return f"✅ Event '{event_summary}' updated"
        except Exception as exc:
            return f"Error update: {exc}"

    def _format_update_draft(
        self,
        data: UpdateEventSchema,
        event_summary: str,
        old_start: pendulum.DateTime,
        new_start: pendulum.DateTime,
        old_end: pendulum.DateTime,
        new_end: pendulum.DateTime,
        old_duration: int,
    ) -> str:
        changes = [
            f"📝 Title: {event_summary} -> {data.summary}"
            if data.summary
            else f"📝 Event: {event_summary}"
        ]
        if data.start_time and old_start.format("DD.MM HH:mm") != new_start.format("DD.MM HH:mm"):
            changes.append(
                f"⏰ Start: {old_start.format('DD.MM HH:mm')} -> {new_start.format('DD.MM HH:mm')}"
            )
        if old_end.format("DD.MM HH:mm") != new_end.format("DD.MM HH:mm"):
            changes.append(
                f"⏰ End: {old_end.format('DD.MM HH:mm')} -> {new_end.format('DD.MM HH:mm')}"
            )
        if data.duration_minutes is not None and old_duration != data.duration_minutes:
            changes.append(
                f"⏱ Duration: {old_duration} min -> {data.duration_minutes} min"
            )
        if data.color_category:
            changes.append(f"🎨 Category -> {data.color_category}")
        if len(changes) == 1:
            changes.append("ℹ️ No changes detected")
        return "✏️ <b>Event edit preview</b>\n" + "\n".join(changes)

    # ------------------------------------------------------------------
    # 5. Delete event
    # ------------------------------------------------------------------

    async def delete_event(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = DeleteEventSchema(**args)

            if dry_run:
                try:
                    request = self.service.events().get(
                        calendarId="primary", eventId=data.event_id
                    )
                    event = await self._execute_async(request)
                    summary = event.get("summary", "Untitled")
                    start_raw = event.get("start", {}).get(
                        "dateTime", event.get("start", {}).get("date", "???")
                    )
                    try:
                        time_str = (
                            pendulum.parse(start_raw)
                            .in_timezone(self.user_tz)
                            .format("DD.MM HH:mm")
                        )
                    except Exception:
                        time_str = start_raw
                    return (
                        f"🗑️ <b>Event deletion preview</b>\n"
                        f"📌 <b>{summary}</b>\n"
                        f"📅 {time_str}\n\n"
                        f"⚠️ This action is irreversible."
                    )
                except Exception:
                    return (
                        f"🗑️ <b>Event deletion preview</b>\n"
                        f"ID: {data.event_id}\n"
                        f"⚠️ (Event not found, possibly already deleted)"
                    )

            request = self.service.events().delete(
                calendarId="primary", eventId=data.event_id
            )
            await self._execute_async(request)
            return "✅ Event deleted."
        except Exception as exc:
            return f"Error delete: {exc}"

    # ------------------------------------------------------------------
    # 6. Week density analytics
    # ------------------------------------------------------------------

    async def get_week_density(self, start_date_str: str) -> str:
        try:
            start_dt = pendulum.parse(start_date_str, tz=self.user_tz)
            end_dt = start_dt.add(days=7)
            events = await self._get_raw_events(start_dt, end_dt)

            daily_load: Dict[str, int] = {
                start_dt.add(days=i).format("YYYY-MM-DD"): 0 for i in range(7)
            }
            for event in events:
                if "dateTime" not in event["start"]:
                    continue
                s = pendulum.parse(event["start"]["dateTime"])
                e = pendulum.parse(event["end"]["dateTime"])
                day_key = s.format("YYYY-MM-DD")
                if day_key in daily_load and "sleep" not in event.get("summary", "").lower():
                    daily_load[day_key] += e.diff(s).in_minutes()

            report = []
            for date, minutes in daily_load.items():
                load_pct = min(100, int((minutes / 600) * 100))
                status = "🟢" if load_pct <= 50 else "🟡" if load_pct <= 80 else "🔴"
                d_obj = pendulum.parse(date)
                report.append(f"{d_obj.format('ddd')}: {status} {load_pct}%")
            return " | ".join(report)
        except Exception:
            return "Density Error"

    # ------------------------------------------------------------------
    # 7. Bulk operations
    # ------------------------------------------------------------------

    async def batch_update_events(self, args: dict) -> str:
        try:
            data = BatchScheduleSchema(**args)
            if not data.moves:
                return "⚠️ Update list is empty."

            results: List[str] = []

            def callback(request_id, response, exception):
                results.append("Err" if exception else "OK")

            batch = self.service.new_batch_http_request(callback=callback)
            for move in data.moves:
                patch_body: dict = {
                    "start": {
                        "dateTime": move["new_start_time"],
                        "timeZone": self.user_tz,
                    }
                }
                if "new_end_time" in move:
                    patch_body["end"] = {
                        "dateTime": move["new_end_time"],
                        "timeZone": self.user_tz,
                    }
                batch.add(
                    self.service.events().patch(
                        calendarId="primary",
                        eventId=move["event_id"],
                        body=patch_body,
                    )
                )

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, batch.execute)
            return f"✅ Successfully updated {len(results)} events."
        except Exception as exc:
            return f"Batch Error: {exc}"

    async def shift_day_tool(self, args: dict) -> str:
        try:
            data = ShiftDaySchema(**args)
            source_dt = pendulum.parse(data.source_date, tz=self.user_tz)
            target_dt = pendulum.parse(data.target_date, tz=self.user_tz)

            diff_days = target_dt.diff(source_dt).in_days()
            if target_dt < source_dt:
                diff_days = -diff_days

            events = await self._get_raw_events(
                source_dt.start_of("day"), source_dt.end_of("day")
            )
            if not events:
                return "🤷‍♂️ No events to shift."

            batch = self.service.new_batch_http_request()
            count = 0
            for event in events:
                if "dateTime" not in event["start"]:
                    continue
                old_start = pendulum.parse(event["start"]["dateTime"])
                old_end = pendulum.parse(event["end"]["dateTime"])
                new_start = old_start.add(days=diff_days)
                new_end = old_end.add(days=diff_days)
                body = {
                    "start": {"dateTime": new_start.isoformat(), "timeZone": self.user_tz},
                    "end": {"dateTime": new_end.isoformat(), "timeZone": self.user_tz},
                }
                batch.add(
                    self.service.events().patch(
                        calendarId="primary", eventId=event["id"], body=body
                    )
                )
                count += 1

            if count > 0:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, batch.execute)
                return f"✅ Shifted {count} events."
            return "No events found."
        except Exception as exc:
            return f"Shift Error: {exc}"

    async def resolve_overlaps(self, args: dict) -> str:
        try:
            data = OptimizeScheduleSchema(**args)
            target_date = pendulum.parse(data.date, tz=self.user_tz)
            fetch_start = target_date.start_of("day").subtract(hours=24)
            fetch_end = target_date.end_of("day").add(hours=24)

            events = await self._get_raw_events(fetch_start, fetch_end)
            start_of_day = target_date.start_of("day")
            end_of_day = target_date.end_of("day")

            day_events = [
                e for e in events
                if "dateTime" in e["start"]
                and pendulum.parse(e["start"]["dateTime"]) < end_of_day
                and pendulum.parse(e["end"]["dateTime"]) > start_of_day
            ]
            if not day_events:
                return "No events to optimize."

            sorted_events = sorted(day_events, key=lambda x: x["start"]["dateTime"])
            first_end = pendulum.parse(sorted_events[0]["end"]["dateTime"])
            current_pointer = first_end.add(minutes=data.buffer_minutes)

            moves = []
            for event in sorted_events[1:]:
                ev_start = pendulum.parse(event["start"]["dateTime"])
                ev_end = pendulum.parse(event["end"]["dateTime"])
                duration = ev_end.diff(ev_start).in_minutes()

                if ev_start < current_pointer:
                    new_start = current_pointer
                    new_end = new_start.add(minutes=duration)
                    moves.append(
                        {
                            "event_id": event["id"],
                            "new_start_time": new_start.isoformat(),
                            "new_end_time": new_end.isoformat(),
                        }
                    )
                    current_pointer = new_end.add(minutes=data.buffer_minutes)
                else:
                    current_pointer = ev_end.add(minutes=data.buffer_minutes)

            if not moves:
                return "✅ Schedule has no overlaps."
            return await self.batch_update_events({"moves": moves})
        except Exception as exc:
            return f"Error optimizing: {exc}"
