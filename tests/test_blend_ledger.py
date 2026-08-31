"""Which blends count against today's food.

The meal plan generator subtracts this from the day's calorie target. The
first cut compared a UTC timestamp against the server's local date, so a blend
logged in the evening could land on the wrong day — and an athlete would be
fed a full day's food on top of a day's blends, or starved of the difference,
while the app reported success either way.
"""

from datetime import datetime, timedelta

import pytest

from controllers.helpers import blend_ledger
from controllers.helpers.blend_ledger import local_day_window_utc


@pytest.fixture(autouse=True)
def east_africa(monkeypatch):
    """Pin the offset so these tests do not depend on deployment config."""
    monkeypatch.setattr(blend_ledger, "LOCAL_UTC_OFFSET_HOURS", 3.0)


def test_the_window_is_exactly_one_day_long():
    start, end = local_day_window_utc(datetime(2026, 8, 12, 9, 30))
    assert end - start == timedelta(days=1)


def test_the_window_starts_at_local_midnight():
    """03:00 UTC is midnight in Nairobi, so that is where the day begins."""
    start, _ = local_day_window_utc(datetime(2026, 8, 12, 9, 30))
    assert start == datetime(2026, 8, 11, 21, 0)


@pytest.mark.parametrize(
    "logged_at_utc,expected_in_window",
    [
        # A 06:00 local session — three hours into a date UTC has not reached.
        (datetime(2026, 8, 12, 3, 0), True),
        # An evening session, well inside the day either way.
        (datetime(2026, 8, 12, 16, 0), True),
        # 23:30 local, which is 20:30 UTC on the same date.
        (datetime(2026, 8, 12, 20, 30), True),
        # 00:30 local, which UTC still calls yesterday. The bug this catches:
        # compared against date.today() it fell outside and went uncounted.
        (datetime(2026, 8, 11, 21, 30), True),
        # Yesterday's evening session must not count against today.
        (datetime(2026, 8, 11, 15, 0), False),
        # Tomorrow's early session must not either.
        (datetime(2026, 8, 12, 21, 30), False),
    ],
)
def test_what_falls_inside_the_athletes_day(logged_at_utc, expected_in_window):
    start, end = local_day_window_utc(datetime(2026, 8, 12, 9, 30))
    assert (start <= logged_at_utc < end) is expected_in_window


def test_the_window_is_half_open_so_midnight_is_counted_once():
    start, end = local_day_window_utc(datetime(2026, 8, 12, 9, 30))
    next_start, _ = local_day_window_utc(end)

    assert next_start == end


def test_an_offset_of_zero_gives_the_utc_day(monkeypatch):
    monkeypatch.setattr(blend_ledger, "LOCAL_UTC_OFFSET_HOURS", 0.0)

    start, end = local_day_window_utc(datetime(2026, 8, 12, 9, 30))

    assert start == datetime(2026, 8, 12, 0, 0)
    assert end == datetime(2026, 8, 13, 0, 0)
