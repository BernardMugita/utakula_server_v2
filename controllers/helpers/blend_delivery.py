"""When a blend kit arrives.

Kits are packed in the morning and go out from noon, so the rule is a single
cut-off in Nairobi time:

* **Paid before 12:00** — same day, 12:00–20:00. That includes the small
  hours: an order paid at 02:00 is packed when the kitchen opens at 8.
* **Paid at 12:00 or later** — the next day, 12:00–20:00. These are packed
  first the next morning, ahead of that day's own orders, which is what
  "prioritised" means here: the queue is ordered by window, then by payment.

Deliveries run Monday to Saturday. A kit due on a Sunday or a public holiday
moves to the next day that is neither, and the order records why, so the
customer is told about the delay rather than left to discover it.

The cut-off is judged when payment confirms, not when the order is placed. An
unpaid order holds no place in the queue. An M-PESA prompt lasts about a
minute, so this only matters for someone who checks out at 11:59.

Times in the database are naive UTC, like the rest of the schema. Only this
module knows the business runs on Nairobi time.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Dict, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")

SAME_DAY_CUTOFF = time(12, 0)
WINDOW_OPENS = time(12, 0)
WINDOW_CLOSES = time(20, 0)

# Public Holidays Act (Cap. 110), as amended through 2024. The two Idds follow
# the moon and are gazetted shortly before; they, and any one-off holiday, are
# added by an admin to ``delivery_holidays``.
_FIXED_HOLIDAYS = {
    (1, 1): "New Year's Day",
    (5, 1): "Labour Day",
    (6, 1): "Madaraka Day",
    (10, 10): "Mazingira Day",
    (10, 20): "Mashujaa Day",
    (12, 12): "Jamhuri Day",
    (12, 25): "Christmas Day",
    (12, 26): "Utamaduni Day",
}


def _easter(year: int) -> date:
    """Western Easter Sunday (the anonymous Gregorian computus)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


@lru_cache(maxsize=16)
def statutory_holidays(year: int) -> Dict[date, str]:
    """Every holiday in ``year`` that can be worked out from the calendar.

    A holiday falling on a Sunday is also observed on the next day that is not
    itself a holiday — Christmas on a Sunday gives a free Tuesday, since
    Monday is already Utamaduni Day.
    """
    days = {date(year, m, d): name for (m, d), name in _FIXED_HOLIDAYS.items()}
    easter = _easter(year)
    days[easter - timedelta(days=2)] = "Good Friday"
    days[easter + timedelta(days=1)] = "Easter Monday"

    for day, name in sorted(days.items()):
        if day.weekday() == 6:
            observed = day + timedelta(days=1)
            while observed in days:
                observed += timedelta(days=1)
            days[observed] = f"{name} (observed)"
    return days


def closed_because(day: date, extra: Optional[Mapping[date, str]] = None) -> Optional[str]:
    """Why nothing is delivered on ``day``, or None if it is a delivery day."""
    if extra and day in extra:
        return extra[day]
    holiday = statutory_holidays(day.year).get(day)
    if holiday:
        return holiday
    if day.weekday() == 6:
        return "Sunday"
    return None


@dataclass(frozen=True)
class DeliverySlot:
    day: date  # Nairobi calendar date
    starts_at: datetime  # naive UTC
    ends_at: datetime  # naive UTC
    same_day: bool
    # The days passed over on the way to ``day``, and why.
    skipped: Tuple[Tuple[date, str], ...] = ()

    @property
    def delayed(self) -> bool:
        return bool(self.skipped)

    @property
    def delay_reason(self) -> Optional[str]:
        """``No deliveries on Sunday 11 Oct or Mashujaa Day (observed) 12 Oct.``"""
        if not self.skipped:
            return None
        parts = [f"{why} {day.day} {day:%b}" for day, why in self.skipped]
        listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]
        return f"No deliveries on {listed}."


def to_local(utc: datetime) -> datetime:
    return utc.replace(tzinfo=timezone.utc).astimezone(NAIROBI)


def _to_utc(day: date, at: time) -> datetime:
    return (
        datetime.combine(day, at, tzinfo=NAIROBI)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )


def next_delivery_day(
    day: date, extra: Optional[Mapping[date, str]] = None
) -> Tuple[date, Tuple[Tuple[date, str], ...]]:
    """``day`` if kits go out on it, else the first one after, with what was skipped."""
    skipped = []
    while (why := closed_because(day, extra)) is not None:
        skipped.append((day, why))
        day += timedelta(days=1)
    return day, tuple(skipped)


def slot_on(day: date, extra: Optional[Mapping[date, str]] = None, *, same_day: bool = False) -> DeliverySlot:
    """The window on ``day``, or on the first delivery day after it."""
    actual, skipped = next_delivery_day(day, extra)
    return DeliverySlot(
        day=actual,
        starts_at=_to_utc(actual, WINDOW_OPENS),
        ends_at=_to_utc(actual, WINDOW_CLOSES),
        same_day=same_day and not skipped,
        skipped=skipped,
    )


def delivery_slot(paid_at: datetime, extra: Optional[Mapping[date, str]] = None) -> DeliverySlot:
    """The window a kit paid for at ``paid_at`` (naive UTC) is delivered in.

    ``extra`` holds the admin-entered holidays; the statutory ones and Sundays
    are always applied.
    """
    local = to_local(paid_at)
    before_cutoff = local.time() < SAME_DAY_CUTOFF
    day = local.date() if before_cutoff else local.date() + timedelta(days=1)
    return slot_on(day, extra, same_day=before_cutoff)


def describe_day(day: date, now: Optional[datetime] = None) -> str:
    today = to_local(now or datetime.utcnow()).date()
    if day == today:
        return "Today"
    if day == today + timedelta(days=1):
        return "Tomorrow"
    return f"{day:%a} {day.day} {day:%b}"


def _label(day: date, now: Optional[datetime]) -> str:
    return f"{describe_day(day, now)}, {WINDOW_OPENS:%H:%M}–{WINDOW_CLOSES:%H:%M}"


def describe(slot: DeliverySlot, now: Optional[datetime] = None) -> str:
    """``Today, 12:00–20:00`` / ``Tomorrow, 12:00–20:00`` / ``Mon 12 Oct, 12:00–20:00``."""
    return _label(slot.day, now)


def describe_window(starts_at: datetime, now: Optional[datetime] = None) -> str:
    """The same label from a stored window start, which is all an order keeps."""
    return _label(to_local(starts_at).date(), now)
