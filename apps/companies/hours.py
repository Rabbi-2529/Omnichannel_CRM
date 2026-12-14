"""Business time: the company's opening hours (Settings -> Business hours) in its own timezone,
without its holidays.

    is_open(company, at)                       inside business hours right now (or at `at`)?
    add_business_minutes(company, start, 90)   the moment 90 working minutes after `start`
    business_seconds_between(company, a, b)    working seconds from a to b (negative if b < a)

SLA timers use these, so a ticket opened on Thursday evening is not late on Sunday morning
(Friday and Saturday closed). A company with no opening hours at all counts every hour.
"""

from __future__ import annotations

import datetime as dt
import zoneinfo

from django.utils import timezone

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_DAYS = 400  # look this far ahead at most (a year of holidays cannot hide every opening hour)


def company_zone(company) -> dt.tzinfo:
    try:
        return zoneinfo.ZoneInfo(company.timezone or "Asia/Dhaka")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return dt.UTC


def _settings(company):
    return getattr(company, "settings", None)


def _holidays(company) -> set[str]:
    company_settings = _settings(company)
    if company_settings is None:
        return set()
    return {str(h.get("date")) for h in company_settings.holidays or [] if isinstance(h, dict)}


def _hours(company) -> dict:
    company_settings = _settings(company)
    return (company_settings.business_hours or {}) if company_settings is not None else {}


def _clock(day: dt.date, text: str, zone) -> dt.datetime | None:
    try:
        hour, minute = (int(x) for x in str(text).split(":")[:2])
    except ValueError:
        return None
    if hour == 24 and minute == 0:  # "24:00" = the end of the day
        return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=zone)
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return dt.datetime.combine(day, dt.time(hour, minute), tzinfo=zone)


def has_hours(company) -> bool:
    return any(_hours(company).get(day) for day in DAYS)


def windows(
    company, day: dt.date, *, zone=None, hours=None, holidays=None
) -> list[tuple[dt.datetime, dt.datetime]]:
    """The open periods of one local day, as aware datetimes (empty on a holiday)."""
    zone = zone or company_zone(company)
    holidays = _holidays(company) if holidays is None else holidays
    if day.isoformat() in holidays:
        return []
    hours = _hours(company) if hours is None else hours
    result = []
    for item in hours.get(DAYS[day.weekday()]) or []:
        if not isinstance(item, list | tuple) or len(item) < 2:
            continue
        start, end = _clock(day, item[0], zone), _clock(day, item[1], zone)
        if start and end and end > start:
            result.append((start, end))
    return sorted(result)


def is_open(company, at: dt.datetime | None = None) -> bool:
    if _settings(company) is None:
        return True
    zone = company_zone(company)
    local = (at or timezone.now()).astimezone(zone)
    return any(start <= local < end for start, end in windows(company, local.date(), zone=zone))


def add_business_minutes(company, start: dt.datetime, minutes: float) -> dt.datetime:
    """`start` plus this many minutes of opening time. Calendar time if the company has no hours."""
    if minutes <= 0:
        return start
    if not has_hours(company):
        return start + dt.timedelta(minutes=minutes)
    zone, hours, holidays = company_zone(company), _hours(company), _holidays(company)
    cursor = start.astimezone(zone)
    left = dt.timedelta(minutes=minutes)
    day = cursor.date()
    for _ in range(MAX_DAYS):
        for open_at, close_at in windows(company, day, zone=zone, hours=hours, holidays=holidays):
            if close_at <= cursor:
                continue
            begin = max(open_at, cursor)
            if begin + left <= close_at:
                return (begin + left).astimezone(dt.UTC)
            left -= close_at - begin
        day += dt.timedelta(days=1)
        cursor = max(cursor, dt.datetime.combine(day, dt.time(0, 0), tzinfo=zone))
    return start + dt.timedelta(minutes=minutes)  # only holidays for a year: fall back to the clock


def business_seconds_between(company, start: dt.datetime, end: dt.datetime) -> int:
    """Opening-time seconds from start to end; negative when end is before start."""
    if end < start:
        return -business_seconds_between(company, end, start)
    if not has_hours(company):
        return int((end - start).total_seconds())
    zone, hours, holidays = company_zone(company), _hours(company), _holidays(company)
    first, last = start.astimezone(zone), end.astimezone(zone)
    total = dt.timedelta()
    day = first.date()
    for _ in range(MAX_DAYS):
        if day > last.date():
            break
        for open_at, close_at in windows(company, day, zone=zone, hours=hours, holidays=holidays):
            begin, finish = max(open_at, first), min(close_at, last)
            if finish > begin:
                total += finish - begin
        day += dt.timedelta(days=1)
    return int(total.total_seconds())
