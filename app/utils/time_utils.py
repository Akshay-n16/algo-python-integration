from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def get_zoneinfo(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        fallback_map = {
            "Asia/Kolkata": "Asia/Calcutta",
            "Asia/Calcutta": "Asia/Kolkata",
        }
        fallback_name = fallback_map.get(timezone_name)
        if fallback_name:
            try:
                return ZoneInfo(fallback_name)
            except ZoneInfoNotFoundError:
                pass
        return ZoneInfo("UTC")


def now_in_timezone(timezone_name: str) -> datetime:
    return datetime.now(get_zoneinfo(timezone_name))


def parse_hhmm(value: str) -> time:
    hour, minute = value.split(":", maxsplit=1)
    return time(hour=int(hour), minute=int(minute))


def is_within_window(current: datetime, start_value: str, end_value: str) -> bool:
    start = parse_hhmm(start_value)
    end = parse_hhmm(end_value)
    current_time = current.timetz().replace(tzinfo=None)
    if start <= end:
        return start <= current_time <= end
    return current_time >= start or current_time <= end


def local_day_bounds_utc_naive(timezone_name: str) -> tuple[datetime, datetime]:
    local_now = now_in_timezone(timezone_name)
    local_start = datetime.combine(local_now.date(), time.min, tzinfo=local_now.tzinfo)
    local_end = local_start + timedelta(days=1)
    utc_start = local_start.astimezone(timezone.utc).replace(tzinfo=None)
    utc_end = local_end.astimezone(timezone.utc).replace(tzinfo=None)
    return utc_start, utc_end
