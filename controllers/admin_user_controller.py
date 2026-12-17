"""Users and the numbers about them, as the admin site shows them.

Every figure in the stats is a count of what is true now. Signup dates are only
known for accounts made since they began to be recorded.
"""

from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from controllers.helpers import audit
from models.athlete_profile_model import AthleteProfileModel
from models.blend_order_model import BlendOrderModel
from models.food_feedback_model import FoodFeedbackModel
from models.food_model import FoodModel
from models.household_model import HouseholdModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from schemas.admin_schema import (
    AdminUserDetail,
    AdminUserRow,
    CountItem,
    FeedbackCounts,
    FoodSignal,
    RoleRequest,
    SuspensionRequest,
    UserStats,
)

REJECTION_SIGNALS = ("removed", "swapped", "disliked")


def _value(enum_or_str) -> Optional[str]:
    return None if enum_or_str is None else getattr(enum_or_str, "value", enum_or_str)


def _iso(value) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _counts(db: Session, column, where=None) -> List[CountItem]:
    query = select(column, func.count()).group_by(column)
    if where is not None:
        query = query.where(where)
    rows = [(_value(label) or "unknown", count) for label, count in db.execute(query)]
    return [CountItem(label=label, count=count) for label, count in sorted(rows, key=lambda r: -r[1])]


def _latest_subscriptions(db: Session, user_ids: Optional[List[str]] = None) -> Dict[str, SubscriptionModel]:
    """Each user's most recent subscription row."""
    query = select(SubscriptionModel).order_by(SubscriptionModel.created_at)
    if user_ids is not None:
        query = query.where(SubscriptionModel.user_id.in_(user_ids))
    latest: Dict[str, SubscriptionModel] = {}
    for sub in db.scalars(query):
        latest[sub.user_id] = sub  # later rows overwrite earlier ones
    return latest


def _membership_names(db: Session) -> Dict[str, str]:
    return {m.id: m.membership_name for m in db.scalars(select(MembershipModel))}


def _feedback(db: Session, where) -> FeedbackCounts:
    rows = db.execute(
        select(FoodFeedbackModel.signal, func.count()).where(where).group_by(FoodFeedbackModel.signal)
    )
    return FeedbackCounts(**{signal: count for signal, count in rows if signal in FeedbackCounts.model_fields})


class AdminUserController:

    def _rows(self, db: Session, users: List[UserModel]) -> List[AdminUserRow]:
        ids = [u.id for u in users]
        if not ids:
            return []
        with_plan = set(db.scalars(select(MealPlanModel.user_id).where(MealPlanModel.user_id.in_(ids))))
        with_metrics = set(db.scalars(
            select(UserMetricsModel.user_id).where(UserMetricsModel.user_id.in_(ids))
        ))
        athletes = set(db.scalars(
            select(AthleteProfileModel.user_id).where(AthleteProfileModel.user_id.in_(ids))
        ))
        subs = _latest_subscriptions(db, ids)
        names = _membership_names(db)
        rows = []
        for user in users:
            sub = subs.get(user.id)
            rows.append(AdminUserRow(
                id=user.id,
                username=user.username,
                email=user.email,
                role=user.role,
                login_type=_value(user.login_type) or "password",
                has_device=bool(user.device_token),
                has_meal_plan=user.id in with_plan,
                has_metrics=user.id in with_metrics,
                is_athlete=user.id in athletes,
                subscription_status=_value(sub.subscription_status) if sub else None,
                membership_name=names.get(sub.membership_id) if sub else None,
                created_at=user.created_at,
                updated_at=user.updated_at,
                last_login_at=user.last_login_at,
                last_active_at=user.last_active_at,
                suspended_at=user.suspended_at,
                suspended_reason=user.suspended_reason,
            ))
        return rows

    def list_users(self, db: Session, search: Optional[str] = None, sort: str = "name") -> List[AdminUserRow]:
        """``sort``: name, or one of the dates, newest first with unknown dates last."""
        by_name = func.lower(UserModel.username)
        query = select(UserModel)
        if sort == "name":
            query = query.order_by(by_name)
        else:
            when = getattr(UserModel, sort)
            query = query.order_by(when.is_(None), when.desc(), by_name)
        if search:
            like = f"%{search.strip().lower()}%"
            query = query.where(or_(
                func.lower(UserModel.username).like(like),
                func.lower(UserModel.email).like(like),
            ))
        return self._rows(db, list(db.scalars(query)))

    def get_user(self, db: Session, user_id: str) -> AdminUserDetail:
        user = db.get(UserModel, user_id)
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        row = self._rows(db, [user])[0]

        metrics = db.scalars(
            select(UserMetricsModel)
            .where(UserMetricsModel.user_id == user.id)
            .order_by(UserMetricsModel.is_current.desc(), UserMetricsModel.created_at.desc())
        ).first()

        sub = _latest_subscriptions(db, [user.id]).get(user.id)
        subscription = None
        if sub is not None:
            subscription = {
                "status": _value(sub.subscription_status),
                "membership": _membership_names(db).get(sub.membership_id),
                "amount_paid": sub.amount_paid,
                "currency": sub.currency,
                "auto_renew": sub.auto_renew,
                "trial_end_date": _iso(sub.trial_end_date),
                "start_date": _iso(sub.subscription_start_date),
                "end_date": _iso(sub.subscription_end_date),
                "next_billing_date": _iso(sub.next_billing_date),
                "grace_period_end_date": _iso(sub.grace_period_end_date),
                "cancelled_at": _iso(sub.cancelled_at),
                "cancellation_reason": sub.cancellation_reason,
            }

        payments = [
            {
                "id": p.id,
                "amount": p.amount,
                "currency": p.currency,
                "status": _value(p.payment_status),
                "method": _value(p.payment_method),
                "reference": p.payment_reference,
                "for": "blend kits" if (p.blend_order_id or p.basket_id) else "subscription",
                "date": _iso(p.payment_date or p.created_at),
                "failure_reason": p.failure_reason,
            }
            for p in db.scalars(
                select(PaymentHistoryModel)
                .where(PaymentHistoryModel.user_id == user.id)
                .order_by(PaymentHistoryModel.created_at.desc())
                .limit(20)
            )
        ]

        plan = db.scalars(select(MealPlanModel).where(MealPlanModel.user_id == user.id)).first()
        meal_plan = None
        if plan is not None:
            days = db.scalars(select(MealPlanDayModel).where(MealPlanDayModel.meal_plan_id == plan.id)).all()
            day_ids = [d.id for d in days]
            meals = db.scalar(
                select(func.count()).select_from(MealPlanMealModel)
                .where(MealPlanMealModel.day_plan_id.in_(day_ids))
            ) if day_ids else 0
            calories = [d.total_calories for d in days if d.total_calories]
            meal_plan = {
                "id": plan.id,
                "type": plan.plan_type,
                "source": plan.source,
                "days": len(days),
                "meals": meals,
                "average_daily_kcal": round(sum(calories) / len(calories)) if calories else None,
                "sharing_paused": plan.sharing_paused_at is not None,
            }

        athlete_row = db.scalars(
            select(AthleteProfileModel).where(AthleteProfileModel.user_id == user.id)
        ).first()
        athlete = None
        if athlete_row is not None:
            athlete = {
                "training_focus": athlete_row.training_focus,
                "sessions_per_week": athlete_row.sessions_per_week,
                "body_goal": athlete_row.body_goal,
                "is_active": athlete_row.is_active,
                "reminders": athlete_row.blend_reminders_enabled,
            }

        household_row = db.scalars(
            select(HouseholdModel).where(HouseholdModel.owner_id == user.id)
        ).first()
        household = {"name": household_row.name} if household_row else None

        detail = AdminUserDetail(
            **row.model_dump(),
            metrics=None if metrics is None else {
                "gender": metrics.gender,
                "age": metrics.age,
                "weight_kg": metrics.weight_kg,
                "height_cm": metrics.height_cm,
                "body_fat_percentage": metrics.body_fat_percentage,
                "activity_level": metrics.activity_level,
                "tdee": metrics.calculated_tdee,
            },
            subscription=subscription,
            payments=payments,
            meal_plan=meal_plan,
            athlete=athlete,
            household=household,
            feedback=_feedback(db, FoodFeedbackModel.user_id == user.id),
            orders=db.scalar(select(func.count()).where(BlendOrderModel.user_id == user.id)) or 0,
        )
        # This page shows someone's health and payment details, so opening it is logged.
        audit.record(db, audit.Action.VIEW, "user", user.id, user.username)
        return detail

    def set_role(self, db: Session, user_id: str, request: RoleRequest, current_user: dict) -> AdminUserRow:
        user = db.get(UserModel, user_id)
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        if user.id == current_user.get("user_id") and request.role != "admin":
            # Otherwise the last admin can lock everyone out of this site.
            raise HTTPException(status.HTTP_409_CONFLICT, "You cannot remove your own admin role")
        user.role = request.role
        db.commit()
        # Removing an admin takes effect on their next request. A new admin has to
        # sign in again, for a token that says so.
        return self._rows(db, [user])[0]

    def suspend(self, db: Session, user_id: str, request: SuspensionRequest, current_user: dict) -> AdminUserRow:
        """Shut an account out, or correct the reason it is. Takes effect on its next request."""
        user = db.get(UserModel, user_id)
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        if user.id == current_user.get("user_id"):
            raise HTTPException(status.HTTP_409_CONFLICT, "You cannot suspend your own account")
        if user.suspended_at is None:
            user.suspended_at = datetime.utcnow()
        user.suspended_reason = request.reason
        db.commit()
        return self._rows(db, [user])[0]

    def restore(self, db: Session, user_id: str) -> AdminUserRow:
        user = db.get(UserModel, user_id)
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        user.suspended_at = user.suspended_reason = None
        db.commit()
        return self._rows(db, [user])[0]

    def stats(self, db: Session) -> UserStats:
        count = lambda query: db.scalar(query) or 0  # noqa: E731

        total = count(select(func.count()).select_from(UserModel))
        subs = _latest_subscriptions(db)
        sub_counts = Counter(_value(s.subscription_status) for s in subs.values())
        sub_counts["no subscription"] = total - len(subs)

        current_metrics = UserMetricsModel.is_current.is_(True)
        planned_counts = (
            select(MealPlanFoodItemModel.food_id, FoodModel.name, func.count().label("n"))
            .join(FoodModel, FoodModel.id == MealPlanFoodItemModel.food_id)
            .group_by(MealPlanFoodItemModel.food_id, FoodModel.name)
            .order_by(func.count().desc())
            .limit(5)
        )
        rejected_counts = (
            select(FoodFeedbackModel.food_id, FoodModel.name, func.count().label("n"))
            .join(FoodModel, FoodModel.id == FoodFeedbackModel.food_id)
            .where(FoodFeedbackModel.signal.in_(REJECTION_SIGNALS))
            .group_by(FoodFeedbackModel.food_id, FoodModel.name)
            .order_by(func.count().desc())
            .limit(5)
        )

        return UserStats(
            total_users=total,
            admins=count(select(func.count()).where(UserModel.role == "admin")),
            with_device=count(select(func.count()).where(
                UserModel.device_token.is_not(None), UserModel.device_token != ""
            )),
            with_meal_plan=count(select(func.count(func.distinct(MealPlanModel.user_id)))),
            on_shared_plan=count(select(func.count()).where(UserModel.active_meal_plan_id.is_not(None))),
            with_metrics=count(select(func.count(func.distinct(UserMetricsModel.user_id)))),
            athletes=count(select(func.count()).select_from(AthleteProfileModel)),
            households=count(select(func.count()).select_from(HouseholdModel)),
            meals_planned=count(select(func.count()).select_from(MealPlanMealModel)),
            login_types=_counts(db, UserModel.login_type),
            subscriptions=[
                CountItem(label=label, count=n)
                for label, n in sorted(sub_counts.items(), key=lambda kv: -kv[1]) if n
            ],
            plan_types=_counts(db, MealPlanModel.plan_type),
            plan_sources=_counts(db, MealPlanModel.source),
            genders=_counts(db, UserMetricsModel.gender, current_metrics),
            activity_levels=_counts(db, UserMetricsModel.activity_level, current_metrics),
            training_focus=_counts(db, AthleteProfileModel.training_focus),
            average_age=db.scalar(select(func.avg(UserMetricsModel.age)).where(current_metrics)),
            average_tdee=db.scalar(select(func.avg(UserMetricsModel.calculated_tdee)).where(current_metrics)),
            feedback=_feedback(db, FoodFeedbackModel.id.is_not(None)),
            most_planned=[FoodSignal(food_id=r[0], name=r[1], count=r[2]) for r in db.execute(planned_counts)],
            most_rejected=[FoodSignal(food_id=r[0], name=r[1], count=r[2]) for r in db.execute(rejected_counts)],
        )
