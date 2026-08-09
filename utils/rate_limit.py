"""Request throttling for the endpoints that must not be brute-forced.

Deliberately dependency-free: the state lives in this process, which means the
allowance is multiplied by the number of uvicorn workers and is lost on restart.
That is the right trade for a single-instance deployment — it removes an
unbounded brute-force window today without adding a package or a service. Move
the counters to Redis before running more than one worker.

Client identity comes from ``request.client.host``. Behind a reverse proxy that
is the proxy's address unless uvicorn is started with ``--proxy-headers`` and
``--forwarded-allow-ips`` naming the proxy, so set those in deployment or every
caller shares one bucket. ``X-Forwarded-For`` is not read directly here because
an unvalidated header is trivially spoofed, which would defeat the limit.
"""

import threading
import time
from collections import deque

from fastapi import HTTPException, Request, status

_SWEEP_EVERY = 256


class SlidingWindowLimiter:
    """Counts hits per key inside a moving time window."""

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be at least 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")

        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._since_sweep = 0

    def check(self, key: str, now: float | None = None) -> float | None:
        """Record a hit against ``key``.

        Returns ``None`` when the request is allowed, otherwise the number of
        seconds the caller should wait. A rejected request is not recorded, so a
        client hammering the endpoint cannot extend its own lockout indefinitely.
        """
        now = time.monotonic() if now is None else now
        cutoff = now - self.window_seconds

        with self._lock:
            bucket = self._hits.get(key)
            if bucket is None:
                bucket = self._hits[key] = deque()

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                return max(0.0, bucket[0] + self.window_seconds - now)

            bucket.append(now)
            self._sweep_occasionally(cutoff)
            return None

    def reset(self, key: str | None = None) -> None:
        """Forget one key, or all of them. Used on success paths and in tests."""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)

    def _sweep_occasionally(self, cutoff: float) -> None:
        """Drop keys whose windows have emptied, so the map stays bounded."""
        self._since_sweep += 1
        if self._since_sweep < _SWEEP_EVERY:
            return

        self._since_sweep = 0
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
            del self._hits[key]


class RateLimit:
    """FastAPI dependency applying a per-client limit to one endpoint.

    Usage::

        @router.post("/auth/login", dependencies=[Depends(RateLimit("login", 10, 60))])
    """

    def __init__(self, name: str, max_requests: int, window_seconds: float) -> None:
        self.name = name
        self.limiter = SlidingWindowLimiter(max_requests, window_seconds)

    async def __call__(self, request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        retry_after = self.limiter.check(f"{self.name}:{client}")

        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again shortly.",
                headers={"Retry-After": str(max(1, int(retry_after) + 1))},
            )


# Attempt cap for the reset flow, keyed on the account rather than the caller's
# address. Per-IP limiting alone does not protect a six-digit code from a
# distributed guesser; this bounds the guesses any single account can receive.
reset_attempts = SlidingWindowLimiter(max_requests=5, window_seconds=900)
