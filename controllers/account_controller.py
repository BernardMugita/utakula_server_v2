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
from sqlalchemy.orm import Session, joinedload

from controllers.athlete_controller import AthleteController
from controllers.blend_order_controller import BlendOrderController
from controllers.helpers.billing import load_subscription, tier_of
from controllers.helpers.blend_delivery import to_local
from controllers.helpers.blend_streak import week_start
from controllers.helpers.dietary_needs import save_needs, saved_needs
from controllers.helpers.feature_access import (
    _FEATURE_NAMES,
    Feature,
    access_summary,
    required_tier,
)
from controllers.helpers.feature_access import access_for
from controllers.helpers.pantry_scope import pantry_scope
from controllers.helpers.plan_choice import active_plan
from controllers.meal_plan_share_controller import _hydrated_week, shared_week
from controllers.helpers.subscription_helpers import (
    calculate_days_remaining,
    get_subscription_message,
    is_subscription_active,
)
from controllers.helpers.tdee_calculator import TDEECalculator
from controllers.payment_controller import PaymentController
from controllers.subscription_controller import SubscriptionController
from models.athlete_profile_model import AthleteProfileModel
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.pantry_item_model import PantryItemModel
from models.user_model import UserModel
from models.blend_log_model import BlendLogModel
from models.blend_order_model import BlendOrderModel
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from models.user_metrics_model import UserMetricsModel
from models.ai_usage_model import AiUsageModel
from utils.groq_client import CHAT_MODEL, PREP_MODEL
from schemas.account_schema import (
    AccountAi,
    AiCapability,
    AiDay,
    AiModel,
    AiPeriod,
    AccountBlends,
    AccountMeals,
    AccountPantry,
    MealDay,
    MealFood,
    PantryLine,
    AccountGoals,
    AccountSubscription,
    BodyMetrics,
    CancelRequest,
    DietaryNeedsRead,
    DietaryNeedsUpdate,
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
MEALS = ("breakfast", "lunch", "supper")
# Items expiring within this many days count as "expiring soon".
SOON_DAYS = 3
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

    # ── Dietary needs ──

    def dietary_needs(self, db: Session, current_user: dict) -> DietaryNeedsRead:
        return DietaryNeedsRead.model_validate(saved_needs(db, str(current_user["user_id"])))

    def update_dietary_needs(
        self, request: DietaryNeedsUpdate, db: Session, current_user: dict
    ) -> DietaryNeedsRead:
        changes = request.model_dump(mode="json", exclude_none=True)
        if not changes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Nothing to update.")
        try:
            save_needs(db, str(current_user["user_id"]), **changes)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return self.dietary_needs(db, current_user)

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

    # ── Meals ──

    def _target(self, db: Session, user_id: str) -> Optional[int]:
        current = db.scalar(select(UserMetricsModel).where(
            UserMetricsModel.user_id == user_id, UserMetricsModel.is_current.is_(True)
        ))
        if not current or not current.calculated_tdee:
            return None
        goal = db.scalar(select(AthleteProfileModel.body_goal).where(AthleteProfileModel.user_id == user_id))
        return round(TDEECalculator.adjust_for_body_goal(current.calculated_tdee, goal or "MAINTENANCE"))

    def meals(self, db: Session, current_user: dict) -> AccountMeals:
        """The week from the plan the user is following, as they eat it.

        A shared plan reads as members see it (frozen while sharing is
        paused); on a family plan each food is this person's own portion.
        """
        user_id = str(current_user["user_id"])
        today = to_local(datetime.utcnow()).strftime("%A")
        target = self._target(db, user_id)
        plan = active_plan(db, user_id)
        if plan is None:
            return AccountMeals(has_plan=False, today=today, daily_target=target)

        mine = str(plan.user_id) == user_id
        week = _hydrated_week(db, plan) if mine else shared_week(db, plan)

        member_id = None
        if plan.plan_type == "FAMILY" and plan.household_id:
            member_id = db.scalar(
                select(HouseholdMemberModel.id).join(HouseholdModel).where(
                    HouseholdModel.id == plan.household_id,
                    HouseholdMemberModel.linked_user_id == user_id,
                )
            )

        days = []
        for day in week:
            meals = {}
            kcal = 0.0
            for meal in MEALS:
                foods = []
                for food in (day.get("meal_plan") or {}).get(meal) or []:
                    grams = float(food.get("grams") or 0)
                    energy = float(food.get("total_calories") or 0)
                    line = MealFood(
                        food_id=food.get("id"), name=food.get("name") or "Food",
                        grams=grams, kcal=round(energy), image_url=food.get("image_url"),
                    )
                    share = next(
                        (p for p in food.get("member_portions") or [] if p.get("member_id") == member_id),
                        None,
                    ) if member_id else None
                    if share:
                        energy = float(share.get("calories") or energy)
                        line.kcal = round(energy)
                        line.grams = float(share.get("grams") or grams)
                        swap = share.get("swap")
                        if swap:
                            line.instead_of = line.name
                            line.food_id = swap.get("food_id")
                            line.name = swap.get("name") or line.name
                            line.grams = float(swap.get("grams") or line.grams)
                            line.image_url = swap.get("image_url")
                    kcal += energy
                    foods.append(line)
                meals[meal] = foods
            macros = day.get("total_macros") or {}
            # Personal plans keep the stored total; a family share is summed.
            total = kcal if member_id else float(day.get("total_calories") or kcal)
            # Macros are the plan's own; on a family plan they scale with the share.
            ratio = (kcal / float(day.get("total_calories"))) if member_id and day.get("total_calories") else 1.0
            days.append(MealDay(
                day=day.get("day") or "",
                is_today=str(day.get("day") or "").lower() == today.lower(),
                kcal=round(total),
                protein_g=round(float(macros.get("protein_g") or 0) * ratio, 1),
                carbs_g=round(float(macros.get("carbs_g") or 0) * ratio, 1),
                fat_g=round(float(macros.get("fat_g") or 0) * ratio, 1),
                meals=meals,
            ))

        owner = None if mine else db.get(UserModel, str(plan.user_id))
        return AccountMeals(
            has_plan=True,
            plan_id=plan.id,
            plan_type=plan.plan_type or "PERSONAL",
            shared_from=(owner.username if owner else "the plan's owner") if not mine else None,
            paused=(not mine) and plan.sharing_paused_at is not None,
            today=today,
            daily_target=target,
            days=days,
        )

    # ── Pantry ──

    def pantry(self, db: Session, current_user: dict) -> AccountPantry:
        """The stock the user cooks from, soonest to expire first.

        A shared pantry is paid for by its owner, so the owner's plan decides
        whether it can be seen, as it does in the app.
        """
        user_id = str(current_user["user_id"])
        scope = pantry_scope(db, user_id)
        if scope.is_shared:
            owner = db.get(UserModel, scope.holder_id)
            access = access_for(db, scope.holder_id, Feature.PANTRY, role=owner.role if owner else None)
        else:
            access = access_for(db, user_id, Feature.PANTRY, role=current_user.get("role"))
        tier = required_tier(Feature.PANTRY)
        if _value(access) == "none":
            return AccountPantry(access="none", required_tier=tier, shared_from=scope.owner_name)

        rows = list(db.scalars(
            select(PantryItemModel)
            .options(joinedload(PantryItemModel.food))
            .where(PantryItemModel.user_id == scope.holder_id, PantryItemModel.quantity_grams > 0)
        ).unique())
        today = to_local(datetime.utcnow()).date()

        def days_left(item):
            return (to_local(item.expires_at).date() - today).days if item.expires_at else None

        lines = [
            PantryLine(
                food_name=item.food.name if item.food else "(removed food)",
                image_url=item.food.image_url if item.food else None,
                quantity_grams=item.quantity_grams,
                unit=item.unit,
                expires_at=item.expires_at,
                days_left=days_left(item),
            )
            for item in rows
        ]
        # Dated items first, soonest first; undated ones after, by name.
        lines.sort(key=lambda l: (l.days_left is None, l.days_left if l.days_left is not None else 0, l.food_name.lower()))
        return AccountPantry(
            access=_value(access),
            required_tier=tier,
            shared_from=scope.owner_name,
            expired=sum(1 for l in lines if l.days_left is not None and l.days_left < 0),
            expiring_soon=sum(1 for l in lines if l.days_left is not None and 0 <= l.days_left <= SOON_DAYS),
            total=len(lines),
            items=lines,
        )

    # ── AI assistant ──

    def ai(self, db: Session, current_user: dict) -> AccountAi:
        """Which models answer the user, what they may ask them to do, and how
        much they have used the assistant. Counts only: no message is kept."""
        user_id = str(current_user["user_id"])
        role = current_user.get("role")
        now = to_local(datetime.utcnow())
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        last_month_start = (month_start - timedelta(days=1)).replace(day=1)
        window_start = (now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)

        # Stored in UTC; local boundaries are converted back for the query.
        offset = now.utcoffset() or timedelta(0)
        since = min(last_month_start, window_start).replace(tzinfo=None) - offset
        rows = list(db.scalars(
            select(AiUsageModel)
            .where(AiUsageModel.user_id == user_id, AiUsageModel.created_at >= since)
        ))

        def period(items) -> AiPeriod:
            items = list(items)
            return AiPeriod(
                turns=len(items),
                requests=sum(r.requests for r in items),
                recipes=sum(r.recipe_requests for r in items),
                tokens=sum(r.prompt_tokens + r.completion_tokens for r in items),
                actions=sum(r.actions for r in items),
                failed=sum(1 for r in items if not r.ok),
            )

        local = [(to_local(r.created_at).replace(tzinfo=None), r) for r in rows]
        ms, lms, ws = (d.replace(tzinfo=None) for d in (month_start, last_month_start, window_start))
        per_day = Counter(when.date() for when, _ in local if when >= ws)

        totals = db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(AiUsageModel.requests), 0),
                func.coalesce(func.sum(AiUsageModel.recipe_requests), 0),
                func.coalesce(func.sum(AiUsageModel.prompt_tokens + AiUsageModel.completion_tokens), 0),
                func.coalesce(func.sum(AiUsageModel.actions), 0),
                func.min(AiUsageModel.created_at),
                func.max(AiUsageModel.created_at),
            ).where(AiUsageModel.user_id == user_id)
        ).one()
        failed = db.scalar(
            select(func.count()).select_from(AiUsageModel)
            .where(AiUsageModel.user_id == user_id, AiUsageModel.ok.is_(False))
        )

        def access(feature: Feature) -> str:
            return _value(access_for(db, user_id, feature, role=role))

        scope = pantry_scope(db, user_id)
        if scope.is_shared:
            owner = db.get(UserModel, scope.holder_id)
            pantry = _value(access_for(db, scope.holder_id, Feature.PANTRY, role=owner.role if owner else None))
        else:
            pantry = access(Feature.PANTRY)

        return AccountAi(
            models=[
                AiModel(id=CHAT_MODEL, name=model_name(CHAT_MODEL), provider=model_provider(CHAT_MODEL),
                        role="Answers your questions and makes changes for you"),
                AiModel(id=PREP_MODEL, name=model_name(PREP_MODEL), provider=model_provider(PREP_MODEL),
                        role="Writes cooking instructions"),
            ],
            capabilities=[
                AiCapability(key="meal_plans", name="Plan and change your meals", access="full"),
                AiCapability(key="pantry", name="Check and update your pantry", access=pantry,
                             required_tier=required_tier(Feature.PANTRY)),
                AiCapability(key="preparation_instructions", name="Write cooking instructions",
                             access=access(Feature.PREPARATION_INSTRUCTIONS),
                             required_tier=required_tier(Feature.PREPARATION_INSTRUCTIONS)),
            ],
            this_month=period(r for when, r in local if when >= ms),
            last_month=period(r for when, r in local if lms <= when < ms),
            all_time=AiPeriod(
                turns=totals[0], requests=int(totals[1]), recipes=int(totals[2]),
                tokens=int(totals[3]), actions=int(totals[4]), failed=failed or 0,
            ),
            first_used_at=totals[5],
            last_used_at=totals[6],
            days=[
                AiDay(date=(ws + timedelta(days=i)).date(), turns=per_day.get((ws + timedelta(days=i)).date(), 0))
                for i in range(30)
            ],
        )


_VENDORS = {"openai": "OpenAI", "meta-llama": "Meta", "moonshotai": "Moonshot AI", "qwen": "Qwen",
            "google": "Google", "mistralai": "Mistral"}


def model_name(model_id: str) -> str:
    """"openai/gpt-oss-120b" → "GPT-OSS 120B"."""
    name = model_id.split("/")[-1]
    parts = name.replace("_", "-").split("-")
    words = []
    for part in parts:
        low = part.lower()
        if low in ("gpt", "oss", "ai") or (low[:-1].replace(".", "").isdigit() and low.endswith("b")):
            words.append(part.upper())
        else:
            words.append(part[:1].upper() + part[1:])
    # "GPT OSS" reads as the product's own "GPT-OSS".
    return " ".join(words).replace("GPT OSS", "GPT-OSS")


def model_provider(model_id: str) -> str:
    vendor = model_id.split("/")[0] if "/" in model_id else ""
    maker = _VENDORS.get(vendor.lower(), vendor.title()) if vendor else None
    return f"{maker} model, served by Groq" if maker else "Served by Groq"
