"""Recording sign-ins, account events and when someone last used the app.

None of it gets in the way of what the person is doing: a failure to record is
logged and dropped, and they are still signed in.
"""

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta
from typing import Dict, Optional, Tuple

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from controllers.helpers.blend_delivery import to_local
from models.auth_event_model import AuthEventModel
from models.user_activity_day_model import UserActivityDayModel
from models.user_model import UserModel
from utils import request_context

logger = logging.getLogger(__name__)


class AuthEvent:
    SIGNUP = "signup"
    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    GOOGLE_LINKED = "google_linked"
    RESET_REQUESTED = "password_reset_requested"
    RESET_FAILED = "password_reset_failed"
    RESET_COMPLETED = "password_reset_completed"
    ACCOUNT_DELETED = "account_deleted"


PASSWORD = "password"
GOOGLE = "google"

# One write per person per this many seconds, however many requests they make.
ACTIVITY_INTERVAL_SECONDS = 300
DEFAULT_RETENTION_DAYS = 90

# Each person's last write, and the day it counted towards.
_last_touch: Dict[str, Tuple[float, date]] = {}
_touch_lock = threading.Lock()


def record(db: Session, event: str, user_id: Optional[str] = None, method: Optional[str] = None,
           reason: Optional[str] = None, anonymous: bool = False) -> None:
    """Write one event and commit. Never raises.

    Call it after the work it describes has been committed. ``anonymous``
    leaves out the address and device, for an account that no longer exists.
    """
    context = None if anonymous else request_context.current()
    try:
        db.add(AuthEventModel(
            user_id=user_id, event=event, method=method, reason=reason,
            ip_address=context.ip_address if context else None,
            user_agent=context.user_agent if context else None,
        ))
        if event == AuthEvent.LOGIN:
            now = datetime.utcnow()
            _stamp(db, user_id, last_login_at=now, last_active_at=now)
            _count_day(db, user_id, now)
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Could not record %s", event, exc_info=True)


def _stamp(db: Session, user_id: str, **values) -> None:
    # updated_at is when the account's details changed, so it is held still.
    db.execute(
        update(UserModel).where(UserModel.id == user_id)
        .values(updated_at=UserModel.updated_at, **values)
        .execution_options(synchronize_session=False)
    )


def _count_day(db: Session, user_id: str, now: datetime) -> None:
    """Mark today as a day this person was active."""
    day = to_local(now).date()
    seen = (
        update(UserActivityDayModel)
        .where(UserActivityDayModel.user_id == user_id, UserActivityDayModel.day == day)
        .values(last_active_at=now)
        .execution_options(synchronize_session=False)
    )
    if db.execute(seen).rowcount:
        return
    try:
        with db.begin_nested():
            db.add(UserActivityDayModel(user_id=user_id, day=day, first_active_at=now, last_active_at=now))
    except IntegrityError:
        # Another request got there first, which is just as good.
        logger.debug("Activity for %s on %s was already counted", user_id, day)


def touch(user_id: str) -> None:
    """Note that this person is using the app now."""
    now = time.monotonic()
    at = datetime.utcnow()
    today = to_local(at).date()
    with _touch_lock:
        last = _last_touch.get(user_id)
        # A new day is written straight away, or a few minutes' use just after
        # midnight would be lost.
        if last is not None and last[1] == today and now - last[0] < ACTIVITY_INTERVAL_SECONDS:
            return
        _last_touch[user_id] = (now, today)

    from connect import SessionLocal

    db = SessionLocal()
    try:
        _stamp(db, user_id, last_active_at=at)
        _count_day(db, user_id, at)
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Could not record activity", exc_info=True)
    finally:
        db.close()


def retention_days() -> int:
    raw = os.getenv("AUTH_EVENT_RETENTION_DAYS", "").strip()
    try:
        return int(raw) if raw else DEFAULT_RETENTION_DAYS
    except ValueError:
        logger.error("AUTH_EVENT_RETENTION_DAYS is not a number; using %s", DEFAULT_RETENTION_DAYS)
        return DEFAULT_RETENTION_DAYS


def purge(db: Session, now: Optional[datetime] = None) -> int:
    """Delete events past the retention period. Zero or less keeps them all."""
    days = retention_days()
    if days <= 0:
        return 0
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)
    removed = db.execute(delete(AuthEventModel).where(AuthEventModel.created_at < cutoff)).rowcount
    db.commit()
    return removed


def purge_job() -> None:
    from connect import SessionLocal

    db = SessionLocal()
    try:
        logger.info("Removed %s old auth events", purge(db))
    except Exception:
        db.rollback()
        logger.exception("Could not remove old auth events")
    finally:
        db.close()
