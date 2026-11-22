"""The signed-in user's own dashboard on the website.

Everything here reads or changes the caller's own records, resolved from their
token; nothing takes a user id from the request. The money and plan rules are
not repeated: cancelling, paying and checking a payment go through the same
controllers the app uses, and their error replies are turned into plain HTTP
errors the website can show.
"""

import json
from collections import Counter
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.athlete_controller import AthleteController
from controllers.blend_order_controller import BlendOrderController
from controllers.helpers.billing import load_subscription, tier_of
from controllers.helpers.blend_delivery import to_local
from controllers.helpers.blend_streak import week_start
from controllers.helpers.feature_access import (
    _FEATURE_NAMES,
    Feature,
    access_summary,
    required_tier,
)
from controllers.helpers.subscription_helpers import (
    calculate_days_remaining,
    get_subscription_message,
    is_subscription_active,
)
from controllers.helpers.tdee_calculator import TDEECalculator
from controllers.payment_controller import PaymentController
from controllers.subscription_controller import SubscriptionController
from models.athlete_profile_model import AthleteProfileModel
from models.blend_log_model import BlendLogModel
from models.blend_order_model import BlendOrderModel
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from models.user_metrics_model import UserMetricsModel
from schemas.account_schema import (
    AccountBlends,
    AccountGoals,
    AccountSubscription,
    BodyMetrics,
    CancelRequest,
    FeatureAccess,
    GoalsUpdate,
    Intake,
    LogLine,
    PaymentLine,
    PaymentProgress,
    PlanOption,
    RenewRequest,
    Streak,
    Training,
    WeekCount,
    WeightPoint,
)
from schemas.payment_schema import CheckoutRequest, PaymentGet
from schemas.subscription_schema import SubscriptionCancel
from utils.enums import BlendOrderStatus, SubscriptionStatus

PAYMENTS_SHOWN = 20
WEEKS_SHOWN = 8
UPCOMING = (BlendOrderStatus.CONFIRMED, BlendOrderStatus.OUT_FOR_DELIVERY)


def _value(enum_or_str) -> Optional[str]:
    return getattr(enum_or_str, "value", enum_or_str)


def _raise_from(reply) -> None:
    """Turn a controller's JSONResponse error into an HTTPException."""
    if isinstance(reply, JSONResponse):
        try:
            body = json.loads(reply.body)
            message = body.get("message") or body.get("detail") or "Request failed."
        except (ValueError, AttributeError):
            message = "Request failed."
        raise HTTPException(reply.status_code, str(message))


class AccountController:
    def __init__(self) -> None:
        self.subscriptions = SubscriptionController()
        self.payments = PaymentController()
        self.orders = BlendOrderController()

    # ── Subscription ──

    def subscription(self, db: Session, current_user: dict) -> AccountSubscription:
        user_id = str(current_user["user_id"])
        role = current_user.get("role")
        subscription = load_subscription(db, user_id)
        membership = subscription.membership if subscription else None
        live = subscription is not None and is_subscription_active(subscription)

        access = access_summary(subscription, role=role)
        features = [
            FeatureAccess(
                key=feature.value,
                name=_FEATURE_NAMES[feature],
                access=access[feature.value],
                required_tier=required_tier(feature),
            )
            for feature in Feature
        ]

        plans = [
            PlanOption(
                membership_id=str(m.id),
                name=m.membership_name,
                tier=tier_of(m),
                price=float(m.membership_price),
                billing_cycle=_value(m.billing_cycle),
                description=m.membership_description,
            )
            for m in db.scalars(
                select(MembershipModel)
                .where(MembershipModel.is_active.is_(True))
                .order_by(MembershipModel.membership_price)
            )
        ]

        if subscription is None:
            return AccountSubscription(
                tier="free", is_active=False, message="You're on Utakula Free.",
                trial_available=True, features=features, plans=plans,
                payments=self._payments(db, user_id),
            )

        current = subscription.subscription_status
        return AccountSubscription(
            tier=tier_of(membership) if live else "free",
            status=_value(current),
            is_active=live,
            plan_name=membership.membership_name if membership else None,
            membership_id=str(membership.id) if membership else None,
            price=float(membership.membership_price) if membership else None,
            billing_cycle=_value(membership.billing_cycle) if membership else None,
            currency=subscription.currency or "KES",
            started_at=subscription.subscription_start_date,
            ends_at=subscription.subscription_end_date,
            days_remaining=calculate_days_remaining(subscription) if live else 0,
            auto_renew=bool(subscription.auto_renew),
            cancelled_at=subscription.cancelled_at,
            trial_ends_at=subscription.trial_end_date if current == SubscriptionStatus.TRIAL else None,
            grace_ends_at=(
                subscription.grace_period_end_date
                if current == SubscriptionStatus.GRACE_PERIOD else None
            ),
            trial_available=not subscription.trial_used and not live,
            can_cancel=live and current in (SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD),
            message=(
                get_subscription_message(subscription) if live
                else "Your plan has ended. Renew to pick up where you left off."
            ),
            features=features,
            plans=plans,
            payments=self._payments(db, user_id),
        )

    def _payments(self, db: Session, user_id: str) -> List[PaymentLine]:
        rows = list(db.scalars(
            select(PaymentHistoryModel)
            .where(PaymentHistoryModel.user_id == user_id)
            .order_by(PaymentHistoryModel.created_at.desc())
            .limit(PAYMENTS_SHOWN)
        ))
        basket_ids = [p.basket_id for p in rows if p.basket_id]
        kits = Counter()
        if basket_ids:
            kits.update(dict(db.execute(
                select(BlendOrderModel.basket_id, func.count())
                .where(BlendOrderModel.basket_id.in_(basket_ids))
                .group_by(BlendOrderModel.basket_id)
            ).all()))
        order_ids = [p.blend_order_id for p in rows if p.blend_order_id]
        names = dict(db.execute(
            select(BlendOrderModel.id, BlendOrderModel.blend_name)
            .where(BlendOrderModel.id.in_(order_ids))
        ).all()) if order_ids else {}

        lines = []
        for p in rows:
            if p.membership_id:
                membership = db.get(MembershipModel, p.membership_id)
                cycle = _value(membership.billing_cycle) if membership else None
                description = (membership.membership_name if membership else "Utakula plan") + (
                    f" · {cycle}" if cycle else ""
                )
                kind = "subscription"
            elif p.basket_id:
                n = kits.get(p.basket_id, 0)
                description = f"{n} blend kit{'s' if n != 1 else ''}"
                kind = "blends"
            else:
                description = f"{names.get(p.blend_order_id, 'Blend')} kit"
                kind = "blends"
            lines.append(PaymentLine(
                payment_id=str(p.id),
                description=description,
                kind=kind,
                amount=float(p.amount),
                currency=p.currency or "KES",
                status=_value(p.payment_status),
                receipt=p.payment_reference,
                failure_reason=p.failure_reason,
                created_at=p.created_at,
                paid_at=p.payment_date,
            ))
        return lines

    def cancel(self, request: CancelRequest, db: Session, current_user: dict) -> AccountSubscription:
        reply = self.subscriptions.cancel_subscription(
            SubscriptionCancel(cancellation_reason=request.reason), db, current_user
        )
        _raise_from(reply)
        return self.subscription(db, current_user)

    async def renew(self, request: RenewRequest, db: Session, current_user: dict) -> PaymentProgress:
        """Pay for a plan with M-PESA: the same checkout as the app's."""
        reply = await self.payments.checkout(
            CheckoutRequest(membership_id=request.membership_id, phone_number=request.phone_number),
            db, current_user,
        )
        _raise_from(reply)
        return self._progress(reply)

    async def payment(self, payment_id: str, db: Session, current_user: dict) -> PaymentProgress:
        try:
            lookup = PaymentGet(payment_id=payment_id)
        except ValidationError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found.")
        reply = await self.payments.payment_status(lookup, db, current_user)
        _raise_from(reply)
        return self._progress(reply)

    @staticmethod
    def _progress(reply) -> PaymentProgress:
        attempt = reply.payload
        return PaymentProgress(
            payment_id=str(attempt.payment_id),
            payment_status=_value(attempt.payment_status),
            message=reply.message,
            receipt=attempt.receipt,
            failure_reason=attempt.failure_reason,
            ends_at=attempt.subscription_end_date,
        )

    # ── Goals ──

    def goals(self, db: Session, current_user: dict) -> AccountGoals:
        user_id = str(current_user["user_id"])
        current = db.scalar(
            select(UserMetricsModel).where(
                UserMetricsModel.user_id == user_id, UserMetricsModel.is_current.is_(True)
            )
        )
        profile = db.scalar(
            select(AthleteProfileModel).where(AthleteProfileModel.user_id == user_id)
        )

        # One point per day: the last entry made that day.
        by_day = {}
        for row in db.scalars(
            select(UserMetricsModel)
            .where(UserMetricsModel.user_id == user_id)
            .order_by(UserMetricsModel.created_at)
        ):
            by_day[row.created_at.date()] = row.weight_kg
        history = [WeightPoint(date=d, weight_kg=w) for d, w in by_day.items()]

        goal = profile.body_goal if profile else None
        target = None
        if current and current.calculated_tdee:
            target = round(TDEECalculator.adjust_for_body_goal(
                current.calculated_tdee, goal or "MAINTENANCE"
            ))

        return AccountGoals(
            metrics=BodyMetrics(
                weight_kg=current.weight_kg,
                height_cm=current.height_cm,
                body_fat_percentage=current.body_fat_percentage,
                activity_level=current.activity_level,
                age=current.age,
                gender=current.gender,
                tdee=current.calculated_tdee,
                updated_at=current.updated_at or current.created_at,
            ) if current else None,
            body_goal=goal,
            can_set_goal=profile is not None,
            daily_target=target,
            training=Training(
                focus=_value(profile.training_focus),
                sessions_per_week=profile.sessions_per_week,
                session_minutes=profile.typical_session_minutes,
                training_days=list(profile.training_days or []),
                training_time=profile.training_time.strftime("%H:%M") if profile.training_time else None,
            ) if profile else None,
            weight_history=history,
        )

    def update_goals(self, request: GoalsUpdate, db: Session, current_user: dict) -> AccountGoals:
        user_id = str(current_user["user_id"])
        changes = request.model_dump(exclude_none=True)
        if not changes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Nothing to update.")

        body = {k: changes[k] for k in ("weight_kg", "body_fat_percentage", "activity_level") if k in changes}
        try:
            if body:
                current = db.scalar(
                    select(UserMetricsModel).where(
                        UserMetricsModel.user_id == user_id, UserMetricsModel.is_current.is_(True)
                    )
                )
                if current is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "Set up your body metrics in the Utakula app first.",
                    )
                # A new row, not an edit, so the weight trend keeps its history.
                values = {
                    "weight_kg": current.weight_kg,
                    "body_fat_percentage": current.body_fat_percentage,
                    "activity_level": current.activity_level,
                    **body,
                }
                current.is_current = False
                db.add(UserMetricsModel(
                    user_id=user_id,
                    gender=current.gender,
                    age=current.age,
                    height_cm=current.height_cm,
                    calculated_tdee=TDEECalculator.calculate_tdee(**values),
                    is_current=True,
                    **values,
                ))

            if "body_goal" in changes:
                profile = db.scalar(
                    select(AthleteProfileModel).where(AthleteProfileModel.user_id == user_id)
                )
                if profile is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "Your goal is saved with an Athlete-0 profile. Set one up in the app first.",
                    )
                profile.body_goal = changes["body_goal"]

            db.commit()
        except Exception:
            db.rollback()
            raise
        return self.goals(db, current_user)

    # ── Blends ──

    def blends(self, db: Session, current_user: dict) -> AccountBlends:
        user_id = str(current_user["user_id"])
        now = datetime.utcnow()
        has_profile = db.scalar(
            select(func.count()).select_from(AthleteProfileModel)
            .where(AthleteProfileModel.user_id == user_id)
        ) > 0

        streak = None
        if has_profile:
            s = AthleteController.streak(db, user_id, now)
            streak = Streak(
                weeks=s.weeks, target=s.target, days_this_week=s.days_this_week,
                remaining=s.remaining, days_left=s.days_left,
                met_this_week=s.met_this_week, at_risk=s.at_risk,
            )

        this_week = week_start(to_local(now).date())
        first_week = this_week - timedelta(weeks=WEEKS_SHOWN - 1)
        since = min(
            now - timedelta(days=30),
            datetime.combine(first_week, datetime.min.time()) - timedelta(days=1),
        )
        logs = list(db.scalars(
            select(BlendLogModel)
            .where(BlendLogModel.user_id == user_id, BlendLogModel.consumed_at >= since)
            .order_by(BlendLogModel.consumed_at.desc())
        ))

        month = [log for log in logs if log.consumed_at >= now - timedelta(days=30)]
        intake = Intake(
            kits=len(month),
            kcal=round(sum(log.kcal for log in month), 1),
            protein_g=round(sum(log.protein_g for log in month), 1),
            carbs_g=round(sum(log.carbs_g for log in month), 1),
            fat_g=round(sum(log.fat_g for log in month), 1),
        )

        per_week = Counter(week_start(to_local(log.consumed_at).date()) for log in logs)
        weeks = [
            WeekCount(week_start=first_week + timedelta(weeks=i), kits=per_week.get(first_week + timedelta(weeks=i), 0))
            for i in range(WEEKS_SHOWN)
        ]

        names = {}
        recent = []
        for log in logs[:10]:
            if log.blend_food_id not in names:
                names[log.blend_food_id] = log.blend.name if log.blend else "Blend"
            recent.append(LogLine(
                blend_name=names[log.blend_food_id], slot=log.slot,
                consumed_at=to_local(log.consumed_at), kcal=log.kcal, protein_g=log.protein_g,
            ))

        rows = list(db.scalars(
            select(BlendOrderModel)
            .where(BlendOrderModel.user_id == user_id)
            .order_by(BlendOrderModel.created_at.desc())
            .limit(50)
        ))
        payments = self.orders._payments_for(db, [o.id for o in rows])
        orders = [self.orders._payload(o, payments.get(o.id)) for o in rows]

        upcoming = sorted(
            (o for o in rows if o.status in UPCOMING),
            key=lambda o: o.delivery_window_start or o.created_at,
        )
        next_delivery = None
        if upcoming:
            next_delivery = next(p for p in orders if p["order_id"] == upcoming[0].id)

        return AccountBlends(
            has_athlete_profile=has_profile,
            streak=streak,
            last_30_days=intake,
            weeks=weeks,
            recent_logs=recent,
            next_delivery=next_delivery,
            orders=orders,
        )
