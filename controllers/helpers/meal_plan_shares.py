"""The rules for who may share a meal plan with whom.

Pure where it can be, so the limit and expiry rules are tested without a
database. The controller owns the queries and the alerts.
"""

from datetime import datetime, timedelta
from typing import Iterable, Optional

from models.meal_plan_share_model import MealPlanShareModel
from utils.enums import ShareStatus

# An invite nobody answers should not hold a seat forever.
INVITE_TTL = timedelta(days=14)

# A pending or accepted share holds one of the owner's seats.
HOLDS_A_SEAT = (ShareStatus.PENDING.value, ShareStatus.ACCEPTED.value)


def is_expired(share: MealPlanShareModel, now: Optional[datetime] = None) -> bool:
    now = now or datetime.utcnow()
    return (
        share.status == ShareStatus.PENDING.value
        and share.expires_at is not None
        and share.expires_at <= now
    )


def effective_status(share: MealPlanShareModel, now: Optional[datetime] = None) -> str:
    """The status, with lapsed invites reported as expired.

    Expiry is read rather than written by a sweep: nothing has to run for an
    invite to stop counting.
    """
    return ShareStatus.EXPIRED.value if is_expired(share, now) else share.status


def seats_taken(shares: Iterable[MealPlanShareModel], now: Optional[datetime] = None) -> int:
    return sum(1 for share in shares if effective_status(share, now) in HOLDS_A_SEAT)


def normalise_email(email: str) -> str:
    return (email or "").strip().lower()
