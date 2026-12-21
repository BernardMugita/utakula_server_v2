"""Counting the API's requests, errors and slow answers.

The middleware only adds to counts in memory, so a request is not held up by a
write. Once a minute they are saved. If the database is down they wait in memory
and are saved when it is back, so an outage shows up afterwards.

Counts are per process, like the limits in utils.rate_limit; with more than one
worker each saves its own and the table adds them up.
"""

import json
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Deque, Dict, List, Optional, Tuple

from sqlalchemy import case, delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.api_health_model import ApiErrorModel, ApiStatModel

logger = logging.getLogger(__name__)

SLOW_MS = 1000
BUCKET_MINUTES = 10
HISTORY_DAYS = 30
# Errors held between saves. Past this the oldest go; the counts stay right.
MAX_WAITING = 500
# Uptime checks ask every few seconds and would drown out everything else.
NOT_COUNTED = {"/health"}

NO_ROUTE = "(no such address)"
OTHER = "(other)"

# Many controllers catch their own refusals and answer 500 with the original
# inside: "401: Token has expired", "Error deleting food: 404: food not found".
_WRAPPED_REFUSAL = re.compile(r"(?:^|: )4\d\d: ")
_BODY_LIMIT = 4096

Key = Tuple[datetime, str, str]
_COUNTED = ("requests", "errors", "refused", "slow", "total_ms")

started_at = datetime.utcnow()
_lock = threading.Lock()
_stats: Dict[Key, Dict[str, int]] = {}
_errors: Deque[dict] = deque(maxlen=MAX_WAITING)


def clean(message: Optional[str]) -> Optional[str]:
    """An error's text without what a customer typed.

    Database errors carry the whole query and its values, which can be anything
    in the account.
    """
    if not message:
        return None
    text = re.split(r"\[SQL:|\[parameters:", message)[0]
    text = re.sub(r"Duplicate entry '.*?' for", "Duplicate entry for", text, flags=re.S)
    text = re.sub(r"input_value=.*?, input_type", "input_type", text, flags=re.S)
    text = re.sub(r"[^\s@'\"<(]+@[^\s@'\">)]+", "[email]", text)
    text = re.sub(r"\+?\d{7,}", "[number]", text)
    return " ".join(text.split())[:300] or None


def _said(body: bytes) -> Optional[str]:
    """What an error reply gave as its reason."""
    try:
        reply = json.loads(body)
    except ValueError:
        return None
    if not isinstance(reply, dict):
        return None
    for name in ("payload", "detail", "message"):
        if isinstance(reply.get(name), str) and reply[name]:
            return reply[name]
    return None


def _bucket(at: datetime) -> datetime:
    return at.replace(minute=at.minute - at.minute % BUCKET_MINUTES, second=0, microsecond=0)


def _add(into: Dict[Key, Dict[str, int]], key: Key, counts: Dict[str, int]) -> None:
    row = into.setdefault(key, dict.fromkeys((*_COUNTED, "max_ms"), 0))
    for name in _COUNTED:
        row[name] += counts[name]
    row["max_ms"] = max(row["max_ms"], counts["max_ms"])


def note(method: str, route: str, status: int, ms: float, message: Optional[str] = None,
         at: Optional[datetime] = None) -> None:
    at = at or datetime.utcnow()
    method, route, ms = method[:10], route[:160], int(ms)
    failed = status >= 500 and not (message and _WRAPPED_REFUSAL.search(message))
    with _lock:
        _add(_stats, (_bucket(at), method, route), {
            "requests": 1, "errors": int(failed), "refused": int(status >= 400 and not failed),
            "slow": int(ms > SLOW_MS), "total_ms": ms, "max_ms": ms,
        })
        if failed:
            _errors.append({"created_at": at, "method": method, "route": route, "status": status,
                            "message": clean(message)})


class ApiHealthMiddleware:
    """Times every request and notes how it ended."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["path"] in NOT_COUNTED:
            await self.app(scope, receive, send)
            return

        began = time.perf_counter()
        status: Optional[int] = None
        body = bytearray()

        async def watch(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif status is not None and status >= 500 and len(body) < _BODY_LIMIT:
                body.extend(message.get("body", b""))
            await send(message)

        def finish(code: int, reason: Optional[str]) -> None:
            try:
                route = getattr(scope.get("route"), "path", None)
                note(scope["method"], route or (NO_ROUTE if code == 404 else OTHER), code,
                     (time.perf_counter() - began) * 1000, reason)
            except Exception:
                logger.warning("Could not count a request", exc_info=True)

        try:
            await self.app(scope, receive, watch)
        except Exception as error:
            finish(500, f"{type(error).__name__}: {error}")
            raise
        if status is not None:  # None: the caller hung up first
            finish(status, _said(bytes(body)) if status >= 500 else None)


def _save(db: Session, key: Key, counts: Dict[str, int]) -> None:
    starts_at, method, route = key
    add = (
        update(ApiStatModel)
        .where(ApiStatModel.starts_at == starts_at, ApiStatModel.method == method, ApiStatModel.route == route)
        .values(
            **{name: getattr(ApiStatModel, name) + counts[name] for name in _COUNTED},
            max_ms=case((ApiStatModel.max_ms < counts["max_ms"], counts["max_ms"]), else_=ApiStatModel.max_ms),
        )
        .execution_options(synchronize_session=False)
    )
    if db.execute(add).rowcount:
        return
    try:
        with db.begin_nested():
            db.add(ApiStatModel(starts_at=starts_at, method=method, route=route, **counts))
    except IntegrityError:
        db.execute(add)  # another worker added the row first


def flush(db: Session) -> None:
    """Save what has been counted since the last time."""
    global _stats
    with _lock:
        stats, _stats = _stats, {}
        errors = list(_errors)
        _errors.clear()
    if not stats:
        return
    try:
        for key, counts in stats.items():
            _save(db, key, counts)
        db.add_all([ApiErrorModel(**error) for error in errors])
        db.commit()
    except Exception:
        db.rollback()
        with _lock:  # put back, to be saved next time
            for key, counts in stats.items():
                _add(_stats, key, counts)
            _errors.extendleft(reversed(errors[:MAX_WAITING - len(_errors)]))
        raise


def flush_job() -> None:
    from connect import SessionLocal

    db = SessionLocal()
    try:
        flush(db)
    except Exception:
        # No traceback: with the database down this is every minute.
        logger.warning("Could not save the API's counts; will try again")
    finally:
        db.close()


def purge(db: Session, now: Optional[datetime] = None) -> int:
    cutoff = (now or datetime.utcnow()) - timedelta(days=HISTORY_DAYS + 1)
    removed: List[int] = [
        db.execute(delete(ApiStatModel).where(ApiStatModel.starts_at < cutoff)).rowcount,
        db.execute(delete(ApiErrorModel).where(ApiErrorModel.created_at < cutoff)).rowcount,
    ]
    db.commit()
    return sum(removed)


def purge_job() -> None:
    from connect import SessionLocal

    db = SessionLocal()
    try:
        purge(db)
    except Exception:
        db.rollback()
        logger.exception("Could not remove old API counts")
    finally:
        db.close()
