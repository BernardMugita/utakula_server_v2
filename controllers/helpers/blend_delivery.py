"""When a blend kit arrives.

Kits are packed in the morning and go out from noon, so the rule is a single
cut-off in Nairobi time:

* **Paid before 12:00** — delivered the same day, 12:00–20:00.
* **Paid at 12:00 or later** — delivered the next day, 12:00–20:00. These are
  packed first the next morning, ahead of that day's own orders, which is what
  "prioritised" means here: the queue is ordered by window, then by payment.

The cut-off is judged when payment confirms, not when the order is placed. An
unpaid order holds no place in the queue. An M-PESA prompt lasts about a
minute, so this only matters for someone who checks out at 11:59.

Times in the database are naive UTC, like the rest of the schema. Only this
module knows the business runs on Nairobi time.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")

SAME_DAY_CUTOFF = time(12, 0)
WINDOW_OPENS = time(12, 0)
WINDOW_CLOSES = time(20, 0)


@dataclass(frozen=True)
class DeliverySlot:
    day: date  # Nairobi calendar date
    starts_at: datetime  # naive UTC
    ends_at: datetime  # naive UTC
    same_day: bool


def to_local(utc: datetime) -> datetime:
    return utc.replace(tzinfo=timezone.utc).astimezone(NAIROBI)


def _to_utc(day: date, at: time) -> datetime:
    return (
        datetime.combine(day, at, tzinfo=NAIROBI)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )


def delivery_slot(paid_at: datetime) -> DeliverySlot:
    """The window a kit paid for at ``paid_at`` (naive UTC) is delivered in."""
    local = to_local(paid_at)
    same_day = local.time() < SAME_DAY_CUTOFF
    day = local.date() if same_day else local.date() + timedelta(days=1)
    return DeliverySlot(
        day=day,
        starts_at=_to_utc(day, WINDOW_OPENS),
        ends_at=_to_utc(day, WINDOW_CLOSES),
        same_day=same_day,
    )


def describe(slot: DeliverySlot, now: Optional[datetime] = None) -> str:
    """``Today, 12:00–20:00`` / ``Tomorrow, 12:00–20:00`` / ``Thu 8 Oct, 12:00–20:00``."""
    today = to_local(now or datetime.utcnow()).date()
    if slot.day == today:
        label = "Today"
    elif slot.day == today + timedelta(days=1):
        label = "Tomorrow"
    else:
        label = f"{slot.day:%a} {slot.day.day} {slot.day:%b}"
    return f"{label}, {WINDOW_OPENS:%H:%M}–{WINDOW_CLOSES:%H:%M}"
