"""Which paid features a user can reach, and how far.

A feature is granted by the membership a subscription points at, through that
membership's ``features`` JSON — not by its type. ``MembershipType`` has six
variants (plus and elite, each monthly and annual), and a check written against
the type has to remember all of them; a check written against the JSON has to
remember none.

Access comes in three strengths:

* ``FULL`` — the membership grants the feature and the subscription is live.
  Trial counts: a trial is a trial *of a tier*, so it unlocks exactly what that
  tier would.
* ``READ_ONLY`` — the membership granted it, but the subscription has lapsed.
  The user can still see what they built (their stock, their blend history) but
  cannot change it or log against it.
* ``NONE`` — no subscription, or a tier that never included the feature.

Admins get ``FULL`` on everything regardless — see ``is_admin``.

Everything that gates a feature — the route dependency, the meal planner, the
chat tools — asks this module, so there is one answer to "can they?".
"""

from enum import Enum
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from controllers.helpers.billing import load_subscription
from controllers.helpers.subscription_helpers import is_subscription_active
from models.subscription_model import SubscriptionModel


class Feature(str, Enum):
    PANTRY = "pantry"
    SHOPPING_LIST = "shopping_list"
    ATHLETE_ZERO = "athlete_zero"
    PREPARATION_INSTRUCTIONS = "preparation_instructions"
    SHARED_MEAL_PLAN = "shared_meal_plans"
    FAMILY_MEAL_PLAN = "family_meal_plans"


class Access(str, Enum):
    FULL = "full"
    READ_ONLY = "read_only"
    NONE = "none"


# What each tier grants. The membership rows carry these as JSON flags; this is
# the canonical list the seed script writes and the error messages quote.
PLUS_FEATURES = (Feature.PANTRY, Feature.SHOPPING_LIST, Feature.SHARED_MEAL_PLAN)
ELITE_FEATURES = PLUS_FEATURES + (
    Feature.ATHLETE_ZERO,
    Feature.PREPARATION_INSTRUCTIONS,
    Feature.FAMILY_MEAL_PLAN,
)

# How many people a plan may be shared with, owner not counted. Plus is a
# partner; Elite is a household. Stored on the membership as
# ``max_shared_users`` so a tier can be retuned without a release.
PLUS_MAX_SHARED_USERS = 1
ELITE_MAX_SHARED_USERS = 6

_FEATURE_NAMES = {
    Feature.PANTRY: "The pantry",
    Feature.SHOPPING_LIST: "The shopping list",
    Feature.ATHLETE_ZERO: "Athlete-0",
    Feature.PREPARATION_INSTRUCTIONS: "Preparation instructions",
    Feature.SHARED_MEAL_PLAN: "Sharing a meal plan",
    Feature.FAMILY_MEAL_PLAN: "Family meal plans",
}


def required_tier(feature: Feature) -> str:
    """The cheapest tier that includes ``feature``."""
    return "plus" if feature in PLUS_FEATURES else "elite"


def access_to(subscription: Optional[SubscriptionModel], feature: Feature) -> Access:
    """How far ``subscription`` reaches into ``feature``."""
    if subscription is None or subscription.membership is None:
        return Access.NONE

    features = subscription.membership.features or {}
    if features.get(feature.value) is not True:
        return Access.NONE

    return Access.FULL if is_subscription_active(subscription) else Access.READ_ONLY


def max_shared_users(subscription: Optional[SubscriptionModel]) -> int:
    """How many people this subscription may share a plan with.

    Read off the membership whether or not the subscription is live: a lapsed
    owner keeps their members, read-only, and needs the number to say whether
    they are over it.
    """
    if subscription is None or subscription.membership is None:
        return 0
    features = subscription.membership.features or {}
    if features.get(Feature.SHARED_MEAL_PLAN.value) is not True:
        return 0
    try:
        return max(int(features.get("max_shared_users", 0)), 0)
    except (TypeError, ValueError):
        return 0


def is_admin(role: Optional[str]) -> bool:
    """Admins reach every paid feature, whatever their subscription says.

    ``role`` is the claim from the caller's token — the same one require_admin
    trusts — so this grants nothing the token does not already assert.
    """
    return role == "admin"


def access_for(db: Session, user_id: str, feature: Feature, role: Optional[str] = None) -> Access:
    if is_admin(role):
        return Access.FULL
    return access_to(load_subscription(db, user_id), feature)


def access_summary(
    subscription: Optional[SubscriptionModel], role: Optional[str] = None
) -> dict[str, str]:
    """Every feature's access level, for the app to draw locks before a tap."""
    if is_admin(role):
        return {feature.value: Access.FULL.value for feature in Feature}
    return {feature.value: access_to(subscription, feature).value for feature in Feature}


def locked_message(feature: Feature, access: Access) -> str:
    name = _FEATURE_NAMES[feature]
    tier = required_tier(feature).capitalize()
    if access == Access.READ_ONLY:
        return f"{name} is read-only while your subscription is inactive. Renew Utakula {tier} to make changes."
    return f"{name} is part of Utakula {tier}. Upgrade to unlock it."


def is_allowed(access: Access, write: bool) -> bool:
    """Whether ``access`` is enough for a read (``write=False``) or a write."""
    if write:
        return access == Access.FULL
    return access in (Access.FULL, Access.READ_ONLY)


def feature_locked(feature: Feature, access: Access) -> HTTPException:
    """The 402 every gate raises, so the app can treat them all as one paywall."""
    return HTTPException(
        status_code=status.HTTP_402_PAYMENT_REQUIRED,
        detail={
            "code": "feature_locked",
            "feature": feature.value,
            "access": access.value,
            "required_tier": required_tier(feature),
            "message": locked_message(feature, access),
        },
    )


def ensure_access(
    db: Session,
    user_id: str,
    feature: Feature,
    write: bool = True,
    role: Optional[str] = None,
) -> Access:
    """Raise the 402 unless the user may use ``feature`` this way."""
    access = access_for(db, user_id, feature, role=role)
    if not is_allowed(access, write):
        raise feature_locked(feature, access)
    return access
