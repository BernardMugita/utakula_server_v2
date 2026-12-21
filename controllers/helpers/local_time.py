"""The user's clock. The server's own is UTC."""

import os
from datetime import datetime, timedelta

WEEK = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


def local_now() -> datetime:
    return datetime.utcnow() + timedelta(hours=float(os.getenv("APP_UTC_OFFSET_HOURS", "3")))


def days_from_today(count: int) -> list[str]:
    """``count`` day names, today first."""
    today = (local_now().weekday() + 1) % 7
    return [WEEK[(today + i) % 7] for i in range(count)]
