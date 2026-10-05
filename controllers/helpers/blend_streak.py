"""The weekly blend streak.

Athletes rest, so the streak is counted in weeks, not days. A week (Monday to
Sunday, Nairobi time) counts when the athlete took a blend on at least as many
days as their profile says they train. Rest days cost nothing; only falling
short of the week's target breaks the streak.

Days, not blends: a pre- and a post-workout blend on the same day are one
training day, so two-a-day athletes do not hit the target by Wednesday.

The current week is still in play. Until it ends, the streak is the run of
completed weeks before it, plus this one once its target is met.

Pure: dates in, status out.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

MAX_TARGET = 7
DEFAULT_TARGET = 3


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_key(day: date) -> str:
    """``2026-W41``, the ISO week, which also starts on a Monday."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def weekly_target(sessions_per_week) -> int:
    return max(1, min(int(sessions_per_week or DEFAULT_TARGET), MAX_TARGET))


@dataclass(frozen=True)
class StreakStatus:
    weeks: int
    target: int
    days_this_week: int
    # Including today.
    days_left: int

    @property
    def met_this_week(self) -> bool:
        return self.days_this_week >= self.target

    @property
    def remaining(self) -> int:
        return max(0, self.target - self.days_this_week)

    @property
    def achievable(self) -> bool:
        return self.remaining <= self.days_left

    @property
    def at_risk(self) -> bool:
        """A streak exists, and the week is tight: at most one day to spare."""
        return (
            self.weeks > 0
            and not self.met_this_week
            and self.achievable
            and self.days_left - self.remaining <= 1
        )


def streak_status(blend_days: Iterable[date], target: int, today: date) -> StreakStatus:
    """``blend_days``: the Nairobi dates on which any blend was logged."""
    per_week = {}
    for day in set(blend_days):
        if day <= today:
            start = week_start(day)
            per_week[start] = per_week.get(start, 0) + 1

    this_week = week_start(today)
    days_this_week = per_week.get(this_week, 0)

    weeks = 0
    cursor = this_week - timedelta(days=7)
    while per_week.get(cursor, 0) >= target:
        weeks += 1
        cursor -= timedelta(days=7)
    if days_this_week >= target:
        weeks += 1

    return StreakStatus(
        weeks=weeks,
        target=target,
        days_this_week=days_this_week,
        days_left=7 - today.weekday(),
    )
