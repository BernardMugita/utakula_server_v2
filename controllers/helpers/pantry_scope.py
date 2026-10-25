"""Whose kitchen a user is stocking.

A pantry belongs to the plan it is cooked from. Someone following their own
plan uses their own stock; someone whose active plan is a partner's or a
household's uses that plan owner's stock, so the two of them see one cupboard
and one shopping list instead of two that each think the rice is theirs.

Their own rows are never touched while they follow someone else's plan, and
come back the moment they switch to their own, leave, or are removed.

While sharing on that plan is paused — the owner lapsed or is over their seat
limit — members cook from their own pantry again. A frozen copy of a cupboard
would only be wrong; stock is live or it is nothing.

The owner's subscription pays for a shared pantry, as it does for the plan.
"""

from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from controllers.helpers.feature_access import Feature, ensure_access
from controllers.helpers.plan_choice import usable_plan
from controllers.meal_plan_share_controller import plan_is_paused
from models.user_model import UserModel


@dataclass(frozen=True)
class PantryScope:
    holder_id: str

    # Set when the stock is someone else's: who, and through which plan.
    owner_name: Optional[str] = None
    meal_plan_id: Optional[str] = None

    @property
    def is_shared(self) -> bool:
        return self.owner_name is not None


def pantry_scope(db: Session, user_id: str) -> PantryScope:
    user_id = str(user_id)
    own = PantryScope(holder_id=user_id)

    # No plan chosen means their own plan, and so their own stock.
    user = db.get(UserModel, user_id)
    if user is None or not user.active_meal_plan_id:
        return own

    plan = usable_plan(db, user_id, user.active_meal_plan_id)
    if plan is None or str(plan.user_id) == user_id or plan_is_paused(db, plan):
        return own

    owner = db.get(UserModel, str(plan.user_id))
    return PantryScope(
        holder_id=str(plan.user_id),
        owner_name=owner.username if owner else "the plan's owner",
        meal_plan_id=plan.id,
    )


def ensure_pantry_access(
    db: Session, user_id: str, write: bool = True, role: Optional[str] = None
) -> PantryScope:
    """The scope, or the 402 for whoever pays for it.

    A member's own tier is beside the point on a shared pantry; the owner's
    is what is checked. The caller's admin role only ever covers their own.
    """
    scope = pantry_scope(db, user_id)
    if scope.is_shared:
        owner = db.get(UserModel, scope.holder_id)
        ensure_access(db, scope.holder_id, Feature.PANTRY, write=write,
                      role=owner.role if owner else None)
    else:
        ensure_access(db, user_id, Feature.PANTRY, write=write, role=role)
    return scope
