"""Which meal plan a user is looking at, and which one reminds them.

A user owns at most one plan and may be a member of others. They choose one
to be active — what the dashboard shows — and, separately, one for meal
reminders, which otherwise follow the active plan.

Both choices are stored as ids and re-checked on every read: a share can be
left or revoked, and a plan deleted, after the choice was made. A choice that
no longer resolves falls back to the user's own plan rather than to nothing.
"""

from typing import Optional

from sqlalchemy.orm import Session

from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.notification_model import NotificationModel
from models.user_model import UserModel
from utils.enums import ShareStatus


def own_plan(db: Session, user_id: str) -> Optional[MealPlanModel]:
    return db.query(MealPlanModel).filter(MealPlanModel.user_id == str(user_id)).first()


def usable_plan(db: Session, user_id: str, meal_plan_id: Optional[str]) -> Optional[MealPlanModel]:
    """The plan, if ``user_id`` owns it or is an accepted member of it."""
    if not meal_plan_id:
        return None
    plan = db.get(MealPlanModel, meal_plan_id)
    if plan is None:
        return None
    if str(plan.user_id) == str(user_id):
        return plan
    member = db.query(MealPlanShareModel).filter(
        MealPlanShareModel.meal_plan_id == plan.id,
        MealPlanShareModel.user_id == str(user_id),
        MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
    ).first()
    return plan if member else None


def active_plan(db: Session, user_id: str) -> Optional[MealPlanModel]:
    user = db.get(UserModel, str(user_id))
    chosen = usable_plan(db, user_id, user.active_meal_plan_id if user else None)
    return chosen or own_plan(db, user_id)


def reminder_plan(db: Session, user_id: str) -> Optional[MealPlanModel]:
    settings = db.query(NotificationModel).filter(NotificationModel.user_id == str(user_id)).first()
    chosen = usable_plan(db, user_id, settings.reminder_meal_plan_id if settings else None)
    return chosen or active_plan(db, user_id)


def forget_plan(db: Session, user_id: str, meal_plan_id: str) -> None:
    """Drop a plan from someone's choices once they can no longer use it.

    Reads would fall back anyway; clearing the ids keeps the stored choice
    honest. Does not commit, so it lands with whatever ended the access.
    """
    user = db.get(UserModel, str(user_id))
    if user is not None and user.active_meal_plan_id == meal_plan_id:
        user.active_meal_plan_id = None
    settings = db.query(NotificationModel).filter(NotificationModel.user_id == str(user_id)).first()
    if settings is not None and settings.reminder_meal_plan_id == meal_plan_id:
        settings.reminder_meal_plan_id = None
