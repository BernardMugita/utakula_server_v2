"""Reading back what an athlete has already drunk today.

The meal plan generator subtracts this from the day's calorie target. Get the
day boundary wrong and it subtracts yesterday's blends from today's food, or
none at all — either way the athlete is fed the wrong amount while the app
reports success, which is worse than not reconciling.
"""

import os
from datetime import datetime, timedelta
from typing import Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.blend_log_model import BlendLogModel

# Blend logs are written with `datetime.utcnow()`, so the day they belong to
# has to be worked out in the same clock. A "day" means the athlete's day, not
# UTC's: someone training at 06:00 in Nairobi is three hours into a date UTC
# has not reached. Overridable so a deployment elsewhere is a config change
# rather than a code change.
LOCAL_UTC_OFFSET_HOURS = float(os.getenv("APP_UTC_OFFSET_HOURS", "3"))


def local_day_window_utc(now_utc: Optional[datetime] = None) -> Tuple[datetime, datetime]:
    """The UTC instants bounding the athlete's current local day.

    Returns [start, end) — half open, so a log written exactly at midnight
    counts once rather than twice.
    """
    now_utc = now_utc or datetime.utcnow()
    offset = timedelta(hours=LOCAL_UTC_OFFSET_HOURS)

    local_now = now_utc + offset
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)

    start_utc = local_midnight - offset
    return start_utc, start_utc + timedelta(days=1)


def kcal_logged_today(
    db: Session, user_id: str, now_utc: Optional[datetime] = None
) -> float:
    """Calories this athlete has already taken as blends today."""
    start, end = local_day_window_utc(now_utc)

    total = (
        db.query(func.coalesce(func.sum(BlendLogModel.kcal), 0.0))
        .filter(
            BlendLogModel.user_id == user_id,
            BlendLogModel.consumed_at >= start,
            BlendLogModel.consumed_at < end,
        )
        .scalar()
    )
    return float(total or 0.0)
