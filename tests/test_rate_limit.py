import pytest

from utils.rate_limit import SlidingWindowLimiter

NOW = 500.0


def test_allows_up_to_the_limit_then_blocks():
    limiter = SlidingWindowLimiter(max_requests=3, window_seconds=60)

    assert [limiter.check("ip", now=NOW) for _ in range(3)] == [None, None, None]

    retry_after = limiter.check("ip", now=NOW)
    assert retry_after is not None
    assert retry_after == pytest.approx(60)


def test_keys_do_not_share_a_budget():
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)

    assert limiter.check("first", now=NOW) is None
    assert limiter.check("second", now=NOW) is None
    assert limiter.check("first", now=NOW) is not None


@pytest.mark.parametrize(
    "description,elapsed,expected_allowed",
    [
        ("still inside the window", 30, False),
        ("one second before the window closes", 59, False),
        ("exactly at the window edge", 60, True),
        ("well past the window", 600, True),
    ],
)
def test_window_slides(description, elapsed, expected_allowed):
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)
    limiter.check("ip", now=NOW)

    allowed = limiter.check("ip", now=NOW + elapsed) is None
    assert allowed is expected_allowed, description


def test_blocked_requests_do_not_extend_the_lockout():
    """A client hammering the endpoint must not keep pushing its own reset out."""
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)
    limiter.check("ip", now=NOW)

    for offset in range(1, 50):
        assert limiter.check("ip", now=NOW + offset) is not None

    # The single recorded hit still ages out on its original schedule.
    assert limiter.check("ip", now=NOW + 60) is None


def test_retry_after_counts_down():
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)
    limiter.check("ip", now=NOW)

    assert limiter.check("ip", now=NOW + 10) == pytest.approx(50)
    assert limiter.check("ip", now=NOW + 45) == pytest.approx(15)


@pytest.mark.parametrize("key", ["ip", None])
def test_reset_clears_the_budget(key):
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)
    limiter.check("ip", now=NOW)
    assert limiter.check("ip", now=NOW) is not None

    limiter.reset(key)
    assert limiter.check("ip", now=NOW) is None


@pytest.mark.parametrize(
    "max_requests,window_seconds",
    [(0, 60), (-1, 60), (1, 0), (1, -5)],
)
def test_rejects_nonsense_configuration(max_requests, window_seconds):
    with pytest.raises(ValueError):
        SlidingWindowLimiter(max_requests=max_requests, window_seconds=window_seconds)


def test_key_map_stays_bounded_under_churn():
    """Distinct keys must not accumulate forever — that would be a memory leak."""
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=10)

    for i in range(5000):
        limiter.check(f"ip-{i}", now=NOW + i)

    assert len(limiter._hits) < 500
