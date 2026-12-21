"""What a completed payment does to a subscription.

Everyone starts on the free tier, which is the absence of a subscription. The
first completed payment creates one; later payments renew or change it. Nothing
else in the app creates a paid subscription — not the trial endpoint, not an
admin route — so every paid day can be traced to a payment row.

The rules for the new period:

* **No subscription, or a lapsed one** — the period starts now.
* **Renewing the same tier while still live** — the new period is stacked on the
  end of the current one, so paying early never loses days. A trial counts: a
  trial converted to paid keeps its remaining trial days.
* **Changing tier while live** — the period starts now, and the unused paid days
  of the old tier are converted at the old price into days of the new one. A
  Plus subscriber with 15 days left who buys Elite gets 30 days of Elite plus
  15 × 600/800 ≈ 11 more. Unpaid trial days are not credited.
* **Grace period** — counts as lapsed for stacking. Grace days were borrowed,
  not bought, so they are not added to the end.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session, joinedload

from controllers.helpers.subscription_helpers import is_subscription_active
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from utils.enums import BillingCycle, PaymentMethod, PaymentStatus, SubscriptionStatus

PERIOD_DAYS = {
    BillingCycle.MONTHLY: 30,
    BillingCycle.QUARTERLY: 90,
    BillingCycle.ANNUAL: 365,
}

TRIAL_DAYS = 14


def period_days(membership: MembershipModel) -> int:
    return PERIOD_DAYS.get(membership.billing_cycle, 30)


def tier_of(membership: Optional[MembershipModel]) -> str:
    """``free``, ``plus`` or ``elite`` — the monthly/annual variants collapse."""
    if membership is None:
        return "free"
    kind = membership.membership_type.name if hasattr(membership.membership_type, "name") else str(membership.membership_type)
    return "elite" if kind.upper().startswith("ELITE") else "plus"


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    credit_days: int = 0


def renewal_window(
    subscription: Optional[SubscriptionModel],
    membership: MembershipModel,
    now: datetime,
) -> Window:
    """The period a payment for ``membership`` buys, given what the user has."""
    days = period_days(membership)

    live = subscription is not None and is_subscription_active(subscription, now=now)
    if not live or subscription.subscription_status == SubscriptionStatus.GRACE_PERIOD:
        return Window(start=now, end=now + timedelta(days=days))

    if str(subscription.membership_id) == str(membership.id):
        return Window(
            start=subscription.subscription_start_date,
            end=max(subscription.subscription_end_date, now) + timedelta(days=days),
        )

    credit = 0
    old = subscription.membership
    if subscription.subscription_status != SubscriptionStatus.TRIAL and old is not None:
        remaining = (subscription.subscription_end_date - now).total_seconds() / 86400
        new_price = float(membership.membership_price) or 1.0
        credit = max(0, int(remaining * float(old.membership_price) / new_price))

    return Window(start=now, end=now + timedelta(days=days + credit), credit_days=credit)


def load_subscription(db: Session, user_id: str) -> Optional[SubscriptionModel]:
    return (
        db.query(SubscriptionModel)
        .options(joinedload(SubscriptionModel.membership))
        .filter(SubscriptionModel.user_id == str(user_id))
        .order_by(SubscriptionModel.created_at.desc())
        .first()
    )


def complete_payment(
    db: Session,
    payment: PaymentHistoryModel,
    *,
    receipt: Optional[str],
    now: Optional[datetime] = None,
) -> SubscriptionModel:
    """Mark ``payment`` paid and grant what it bought. Does not commit.

    The caller holds a row lock on ``payment`` and has checked it is still
    PENDING; that pair is what stops a callback and a status poll that arrive
    together from granting the period twice.
    """
    now = now or datetime.utcnow()
    membership = db.get(MembershipModel, payment.membership_id)
    subscription = load_subscription(db, payment.user_id)
    window = renewal_window(subscription, membership, now)

    if subscription is None:
        subscription = SubscriptionModel(user_id=str(payment.user_id), trial_used=False)
        db.add(subscription)

    subscription.membership_id = str(membership.id)
    subscription.membership = membership
    subscription.subscription_status = SubscriptionStatus.ACTIVE
    subscription.subscription_start_date = window.start
    subscription.subscription_end_date = window.end
    subscription.next_billing_date = window.end
    subscription.payment_method = payment.payment_method or PaymentMethod.MPESA
    subscription.payment_reference = receipt
    subscription.amount_paid = payment.amount
    subscription.auto_renew = True
    subscription.cancelled_at = None
    subscription.cancellation_reason = None
    subscription.grace_periods_used = 0
    subscription.grace_period_start_date = None
    subscription.grace_period_end_date = None
    db.flush()

    payment.subscription_id = str(subscription.id)
    payment.payment_status = PaymentStatus.COMPLETED
    payment.payment_date = now
    payment.payment_reference = receipt
    payment.payment_metadata = {
        **(payment.payment_metadata or {}),
        "period_start": window.start.isoformat(),
        "period_end": window.end.isoformat(),
        "credit_days": window.credit_days,
    }
    return subscription


# Finds the reasons underpaid_reason writes; admins are alerted to them.
UNDERPAID_PATTERN = "Paid % but % was due"


def underpaid_reason(paid: float, due: float) -> str:
    return f"Paid {paid:g} but {due:g} was due"


def fail_payment(payment: PaymentHistoryModel, reason: str) -> None:
    payment.payment_status = PaymentStatus.FAILED
    payment.failure_reason = reason[:500] if reason else "Payment was not completed"
