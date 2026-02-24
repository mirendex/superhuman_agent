"""
Pure formatting utilities for Google Calendar events.

Deliberately free of I/O and Google API calls — making it trivially testable.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

import pendulum

from src.tools.calendar._schemas import CATEGORY_EMOJI

# ---------------------------------------------------------------------------
# Keyword → category mapping for icon derivation
# Ordered from most-specific to least-specific to avoid false positives.
# ---------------------------------------------------------------------------

_KEYWORD_CATEGORY: Dict[str, str] = {
    "sleep":      "sleep",
    "workout":    "sport",
    "gym":        "sport",
    "sport":      "sport",
    "university": "college",
    "college":    "college",
    "lecture":    "college",
    "english":    "english",
    "breakfast":  "banana",
    "lunch":      "banana",
    "food":       "banana",
    "clean":      "chores",
    "shop":       "chores",
    "home":       "chores",
    "transport":  "transport",
    "road":       "transport",
    "code":       "work",
    "work":       "work",
}


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def get_event_icon(summary: str) -> str:
    """Derive a category emoji from an event title using keyword matching."""
    lower = summary.lower()
    for keyword, category in _KEYWORD_CATEGORY.items():
        if keyword in lower:
            return CATEGORY_EMOJI.get(category, "📌")
    return CATEGORY_EMOJI["unknown"]


def get_event_status(
    start_dt: pendulum.DateTime,
    end_dt: pendulum.DateTime,
    now: pendulum.DateTime,
    is_today: bool,
) -> Tuple[str, str, str]:
    """
    Compute display metadata for a timed event.

    Returns:
        status_icon: e.g. ``"✅"``, ``"🔥"``, ``"🕒"``
        time_str:    e.g. ``"09:00-10:30"`` or ``"~09:00-10:30~"``
        state_mark:  e.g. ``"[DONE]"``, ``"◀️ [IN PROGRESS]"``, ``""``
    """
    time_range = f"{start_dt.format('HH:mm')}-{end_dt.format('HH:mm')}"

    if not is_today:
        return "🕒", time_range, ""
    if end_dt < now:
        return "✅", f"~{time_range}~", "[DONE]"
    if start_dt <= now <= end_dt:
        return "🔥", time_range, "◀️ [IN PROGRESS]"
    return "🕒", time_range, ""


def format_event_line(
    event: dict,
    user_tz: str,
    now: pendulum.DateTime,
) -> Tuple[str, str]:
    """
    Format a single Google Calendar API event dict into a display line.

    Returns:
        ``(day_str, line)`` where *day_str* is ``"DD.MM (dddd)"`` and
        *line* is the formatted HTML string ready for Telegram.
    """
    event_id = event.get("id", "no-id")
    summary = event.get("summary", "Untitled")

    # All-day event
    if "date" in event["start"]:
        dt = pendulum.parse(event["start"]["date"])
        day_str = dt.format("DD.MM (dddd)")
        line = f"[ID: {event_id}] 🛑 ALL DAY BUSY | {summary}\n"
        return day_str, line

    # Timed event
    start_dt = pendulum.parse(event["start"]["dateTime"]).in_timezone(user_tz)
    end_dt = pendulum.parse(event["end"]["dateTime"]).in_timezone(user_tz)
    day_str = start_dt.format("DD.MM (dddd)")
    icon = get_event_icon(summary)
    is_today = start_dt.date() == now.date()
    duration_hours = end_dt.diff(start_dt).in_hours()

    # Long / multi-day event
    if duration_hours >= 24 or start_dt.day != end_dt.day:
        line = (
            f"[ID: {event_id}] 🛑 {icon} LONG EVENT "
            f"(Until {end_dt.format('DD.MM HH:mm')}) | <b>{summary}</b>\n"
        )
        return day_str, line

    status_icon, time_str, state_mark = get_event_status(start_dt, end_dt, now, is_today)
    state_part = f" {state_mark}" if state_mark else ""
    line = (
        f"[ID: {event_id}] {status_icon} {time_str} | "
        f"{icon} <b>{summary}</b>{state_part}\n"
    )
    return day_str, line
