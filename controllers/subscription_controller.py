"""A user's plan: what they have, trying a tier, and stopping renewal.

Every user starts on the free tier, which is simply having no subscription row.
Paid time is only ever granted by a completed payment (see
``controllers.helpers.billing``) or by the one free trial each user gets. There
is deliberately no endpoint that changes a subscription's tier: an upgrade is a
purchase, and goes through /payments/checkout.

Every method acts on the caller's own subscription, resolved from their token.
None takes a user or subscription id from the request body.
"""

import logging
from datetime import datetime, timedelta

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from controllers.helpers import alerts
from controllers.helpers.billing import TRIAL_DAYS, load_subscription, tier_of
from controllers.helpers.feature_access import access_summary, is_admin
from controllers.meal_plan_share_controller import sync_owner_sharing
from controllers.helpers.subscription_helpers import (
    calculate_days_remaining,
    get_subscription_message,
    is_subscription_active,
    should_show_payment_prompt,
)
from models.membership_model import MembershipModel
from models.subscription_model import SubscriptionModel
from schemas.subscription_schema import (
    CancelSubscriptionResponse,
    CreateSubscriptionResponse,
    RetrieveSubscriptionResponse,
    StartTrialRequest,
    SubscriptionCancel,
    SubscriptionRead,
    SubscriptionStatusResponse,
)
from models.alert_model import AlertModel
from utils.enums import AlertType, SubscriptionStatus

# How far ahead a plan that will not renew is warned about.
ENDING_NOTICE = timedelta(days=3)

logger = logging.getLogger(__name__)


def _read(subscription: SubscriptionModel) -> SubscriptionRead:
    read = SubscriptionRead.model_validate(subscription)
    read.days_remaining = calculate_days_remaining(subscription)
    return read


class SubscriptionController:
    def check_subscription_status(self, db: Session, current_user: dict) -> SubscriptionStatusResponse:
        """The caller's tier, its state, and what each paid feature allows."""
        subscription = load_subscription(db, current_user["user_id"])
        role = current_user.get("role")

        if subscription is None:
            return SubscriptionStatusResponse(
                has_active_subscription=False,
                features_available=False,
                message="You're on Utakula Free.",
                tier="free",
                trial_available=True,
                is_admin=is_admin(role),
                features=access_summary(None, role=role),
            )

        live = is_subscription_active(subscription)
        membership = subscription.membership

        return SubscriptionStatusResponse(
            has_active_subscription=live,
            subscription_status=subscription.subscription_status,
            days_remaining=calculate_days_remaining(subscription),
            features_available=live,
            message=get_subscription_message(subscription) if live else "Your plan has ended. Renew to pick up where you left off.",
            # A lapsed subscriber is back on free; the membership is still
            # reported so the app can offer to renew that tier.
            tier=tier_of(membership) if live else "free",
            membership_id=str(membership.id) if membership else None,
            membership_name=membership.membership_name if membership else None,
            subscription_end_date=subscription.subscription_end_date,
            auto_renew=subscription.auto_renew,
            trial_available=not subscription.trial_used and not live,
            show_payment_prompt=should_show_payment_prompt(subscription),
            is_admin=is_admin(role),
            features=access_summary(subscription, role=role),
        )

    def start_trial(self, request: StartTrialRequest, db: Session, current_user: dict):
        """Fourteen days of a tier, once per user."""
        user_id = str(current_user["user_id"])

        membership = db.get(MembershipModel, str(request.membership_id))
        if membership is None or not membership.is_active:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=CreateSubscriptionResponse(
                    status="error", message="That plan is not available.", payload=""
                ).dict(),
            )

        subscription = load_subscription(db, user_id)
        if subscription is not None and (subscription.trial_used or is_subscription_active(subscription)):
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=CreateSubscriptionResponse(
                    status="error",
                    message="You've already used your free trial.",
                    payload="",
                ).dict(),
            )

        now = datetime.utcnow()
        end = now + timedelta(days=TRIAL_DAYS)
        if subscription is None:
            subscription = SubscriptionModel(user_id=user_id)
            db.add(subscription)

        subscription.membership_id = str(membership.id)
        subscription.subscription_status = SubscriptionStatus.TRIAL
        subscription.trial_used = True
        subscription.trial_start_date = now
        subscription.trial_end_date = end
        subscription.subscription_start_date = now
        subscription.subscription_end_date = end
        subscription.next_billing_date = None
        subscription.auto_renew = False
        subscription.currency = "KES"
        db.commit()
        db.refresh(subscription)

        return CreateSubscriptionResponse(
            status="success",
            message=f"Your {TRIAL_DAYS}-day {membership.membership_name} trial has started.",
            payload=_read(subscription),
        )

    def get_user_subscription(self, db: Session, current_user: dict):
        subscription = load_subscription(db, current_user["user_id"])
        if subscription is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=RetrieveSubscriptionResponse(
                    status="error", message="You're on Utakula Free.", payload=""
                ).dict(),
            )
        return RetrieveSubscriptionResponse(
            status="success", message="User subscription details", payload=_read(subscription)
        )

    def cancel_subscription(self, request: SubscriptionCancel, db: Session, current_user: dict):
        """Stop renewal. Paid time already bought runs out as normal."""
        subscription = load_subscription(db, current_user["user_id"])
        if subscription is None or not is_subscription_active(subscription):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=CancelSubscriptionResponse(
                    status="error", message="You don't have a plan to cancel.", payload=""
                ).dict(),
            )

        subscription.subscription_status = SubscriptionStatus.CANCELLED
        subscription.cancelled_at = datetime.utcnow()
        subscription.cancellation_reason = request.cancellation_reason
        subscription.auto_renew = False
        db.commit()
        db.refresh(subscription)

        return CancelSubscriptionResponse(
            status="success",
            message=f"Cancelled. You keep your plan until {subscription.subscription_end_date.strftime('%d %B %Y')}.",
            payload=_read(subscription),
        )

    def process_subscription_expiry(self, db: Session):
        """Daily job: move ended subscriptions along.

        Access is already cut off at the end date by is_subscription_active, so
        this job is about statuses and the grace period, not about security —
        a late run cannot leave anyone with time they did not pay for.

        * A trial that ends becomes EXPIRED. Nothing was paid, so there is no
          payment to give grace on.
        * A paid period that ends with renewal on gets a 7-day grace period,
          twice, then EXPIRED.
        * A cancelled period that ends becomes EXPIRED.
        """
        try:
            now = datetime.utcnow()
            ended = db.query(SubscriptionModel).filter(
                SubscriptionModel.subscription_end_date <= now,
                SubscriptionModel.subscription_status.in_([
                    SubscriptionStatus.TRIAL,
                    SubscriptionStatus.ACTIVE,
                    SubscriptionStatus.GRACE_PERIOD,
                    SubscriptionStatus.CANCELLED,
                ]),
            ).all()

            for subscription in ended:
                current = subscription.subscription_status
                if current in (SubscriptionStatus.TRIAL, SubscriptionStatus.CANCELLED):
                    subscription.subscription_status = SubscriptionStatus.EXPIRED

                elif current == SubscriptionStatus.ACTIVE and subscription.auto_renew:
                    self._start_grace(subscription, now, number=1)

                elif current == SubscriptionStatus.GRACE_PERIOD and subscription.grace_periods_used < 2:
                    self._start_grace(subscription, now, number=2)

                else:
                    subscription.subscription_status = SubscriptionStatus.EXPIRED

            db.commit()

            # A subscription that just stopped covering sharing pauses it, so
            # the owner and their members hear about it today rather than at
            # their next visit.
            for subscription in ended:
                if subscription.subscription_status == SubscriptionStatus.EXPIRED:
                    sync_owner_sharing(db, subscription.user_id)
                self._tell_ended(db, subscription)

            warned = self._warn_ending(db, now)

            return {
                "status": "success",
                "message": f"Processed {len(ended)} ended subscriptions; warned {warned} ending soon",
            }

        except Exception as e:
            db.rollback()
            logger.exception("Expiry job failed")
            return {"status": "error", "message": f"Error processing expirations: {str(e)}"}

    @staticmethod
    def _plan_name(subscription: SubscriptionModel) -> str:
        return f"Utakula {tier_of(subscription.membership).capitalize()}"

    def _tell_ended(self, db: Session, subscription: SubscriptionModel) -> None:
        """Into the inbox and onto the phone: grace started, or back on Free.

        Never raises. The statuses are already committed, and a failed alert
        must not report the job as failed or stop the next user's.
        """
        try:
            plan = self._plan_name(subscription)
            if subscription.subscription_status == SubscriptionStatus.GRACE_PERIOD:
                ends = subscription.grace_period_end_date
                alerts.notify(
                    db, subscription.user_id, AlertType.SUBSCRIPTION_GRACE,
                    title=f"{plan} didn't renew",
                    body=(
                        f"Pay by {ends.day} {ends:%B} to keep everything as it is. "
                        "Until then your plan works as normal."
                    ),
                    data={"kind": "subscription"},
                )
            elif subscription.subscription_status == SubscriptionStatus.EXPIRED:
                alerts.notify(
                    db, subscription.user_id, AlertType.SUBSCRIPTION_ENDED,
                    title=f"{plan} has ended",
                    body=(
                        "You're on Utakula Free. Your meal plan is still yours to "
                        "change; renew to get the rest back where you left it."
                    ),
                    data={"kind": "subscription"},
                )
        except Exception:
            db.rollback()
            logger.warning("Could not tell %s their plan ended", subscription.user_id, exc_info=True)

    def _warn_ending(self, db: Session, now: datetime) -> int:
        """Warn, once per end date, about a plan that is about to stop.

        Only plans that will not renew on their own: a trial, a cancelled
        plan, or one with renewal switched off. Returns how many were warned.
        """
        soon = db.query(SubscriptionModel).filter(
            SubscriptionModel.subscription_end_date > now,
            SubscriptionModel.subscription_end_date <= now + ENDING_NOTICE,
            SubscriptionModel.subscription_status.in_([
                SubscriptionStatus.TRIAL,
                SubscriptionStatus.CANCELLED,
                SubscriptionStatus.ACTIVE,
            ]),
        ).all()

        warned = 0
        for subscription in soon:
            if subscription.subscription_status == SubscriptionStatus.ACTIVE and subscription.auto_renew:
                continue
            ends = subscription.subscription_end_date
            key = ends.strftime("%Y-%m-%d")
            already = any(
                (alert.data or {}).get("ends") == key
                for alert in db.query(AlertModel).filter(
                    AlertModel.user_id == str(subscription.user_id),
                    AlertModel.alert_type == AlertType.SUBSCRIPTION_ENDING.value,
                )
            )
            if already:
                continue
            try:
                trial = subscription.subscription_status == SubscriptionStatus.TRIAL
                what = "Your free trial" if trial else self._plan_name(subscription)
                alerts.notify(
                    db, subscription.user_id, AlertType.SUBSCRIPTION_ENDING,
                    title=f"{what} ends {ends:%A}",
                    body=(
                        "Pay before then to keep sharing, your stock and the "
                        "rest. Your meal plan stays yours either way."
                    ),
                    data={"kind": "subscription", "ends": key},
                )
                warned += 1
            except Exception:
                db.rollback()
                logger.warning("Could not warn %s their plan ends", subscription.user_id, exc_info=True)
        return warned

    @staticmethod
    def _start_grace(subscription: SubscriptionModel, now: datetime, number: int) -> None:
        subscription.subscription_status = SubscriptionStatus.GRACE_PERIOD
        subscription.grace_period_start_date = now
        subscription.grace_period_end_date = now + timedelta(days=7)
        subscription.subscription_end_date = subscription.grace_period_end_date
        subscription.grace_periods_used = number
