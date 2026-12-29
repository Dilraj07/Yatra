"""Trips happen in India, so every clock time the app shows or accepts is IST."""
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))


def ist_today() -> date:
    return datetime.now(IST).date()


def at_ist(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, IST)


def parse_clock(value: Any) -> time | None:
    try:
        return time.fromisoformat(str(value).strip().zfill(5))
    except (TypeError, ValueError):
        return None


def parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def fmt_day(value: date | datetime) -> str:
    if isinstance(value, datetime):
        value = value.astimezone(IST).date()
    return f"{value.day} {value:%b %Y}"


def fmt_when(value: datetime | None) -> str:
    if value is None:
        return "time to be decided"
    local = value.astimezone(IST)
    return f"{local:%a} {local.day} {local:%b, %H:%M}"
