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


def accepted_member_ids(shares: Iterable[MealPlanShareModel]) -> list[str]:
    """What the legacy ``meal_plan.members`` column should say."""
    return sorted(str(s.user_id) for s in shares if s.status == ShareStatus.ACCEPTED.value)


def is_paused(owner_can_share: bool, seats: int, limit: int) -> bool:
    """Whether a plan's sharing is frozen to read-only.

    Two ways in: the owner's subscription no longer covers sharing (lapsed,
    or never did), or they hold more seats than their tier allows — an Elite
    household after a move down to Plus. Members keep seeing the plan either
    way; what stops is editing it and inviting to it, until the owner renews
    or removes people.
    """
    return not owner_can_share or seats > limit
