"""What Athlete-0 tells people, and making sure it says each thing once.

Every push goes through ``notify``, which first claims a row in
``blend_notification_log`` keyed on (user, kind, occurrence). The reminder
sweep runs in every worker process, and a callback and a poll can settle the
same payment. The unique key makes the second claimant stay quiet. Delivery is
at most once: a claim whose push then fails is not retried, which is the right
side to err on for a nudge.

The message builders are pure, so their wording is tested without Firebase.
"""

import logging
from typing import Dict, Optional, Sequence, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from controllers.helpers import alerts, push
from controllers.helpers.blend_delivery import describe_window
from controllers.helpers.blend_streak import StreakStatus
from models.blend_notification_log_model import BlendNotificationLogModel
from models.blend_order_model import BlendOrderModel
from utils.enums import AlertType

logger = logging.getLogger(__name__)

Message = Tuple[str, str]


def claim(db: Session, user_id: str, kind: str, key: str) -> bool:
    """Record that this notification is going out. False if it already has.

    Commits, so a claim is visible to every other worker before the push is
    sent.
    """
    db.add(BlendNotificationLogModel(user_id=str(user_id), kind=kind, dedupe_key=key))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def notify(
    db: Session,
    user_id: str,
    kind: str,
    key: str,
    message: Message,
    data: Optional[Dict[str, str]] = None,
) -> bool:
    """Claim, then send. True only if this call sent it."""
    if not claim(db, user_id, kind, key):
        return False
    title, body = message
    return push.send_push(db, user_id, title, body, {"kind": kind, **(data or {})})


# ── Orders ───────────────────────────────────────────────────────────────────


def _fresh(order: BlendOrderModel) -> str:
    items = [f"{i['grams']:g} g {i['name']}" for i in order.buy_fresh or []]
    if not items:
        return ""
    listed = items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]
    return f" Have ready: {listed}."


def order_message(
    order: BlendOrderModel, event: str, failure_reason: Optional[str] = None, kits: int = 1
) -> Message:
    blend = order.blend_name
    window = describe_window(order.delivery_window_start) if order.delivery_window_start else None
    delay = f"{order.delivery_delay_reason} " if order.delivery_delay_reason else ""

    # A cart paid for at once is confirmed (or not) in one message.
    if kits > 1 and event == "confirmed":
        return (
            f"{kits} kits ordered",
            f"{delay}Arriving together {window}.{_fresh(order)}",
        )
    if kits > 1 and event == "payment_failed":
        reason = f"{failure_reason}. " if failure_reason else ""
        return (
            "Payment didn't go through",
            f"{reason}Your {kits} kits haven't been ordered. Try again from your cart.",
        )
    if event == "confirmed":
        return (
            f"{blend} kit ordered",
            f"{delay}Arriving {window}.{_fresh(order)}",
        )
    if event == "rescheduled":
        return (
            "Delivery moved",
            f"{delay}Your {blend} kit now arrives {window}.",
        )
    if event == "payment_failed":
        reason = f"{failure_reason}. " if failure_reason else ""
        return (
            "Payment didn't go through",
            f"{reason}Your {blend} kit hasn't been ordered. Try again from the app.",
        )
    if event == "out_for_delivery":
        return (
            f"Your {blend} kit is on its way",
            f"Arriving by 20:00 today.{_fresh(order)}",
        )
    if event == "delivered":
        timing = "before you train" if order.slot == "pre" else "after your session"
        return (
            f"{blend} kit delivered",
            f"Blend it {timing}. The card in the box has the steps.",
        )
    if event == "cancelled":
        reason = f": {order.cancellation_reason}" if order.cancellation_reason else ""
        return (
            "Order cancelled",
            f"Your {blend} kit order was cancelled{reason}. "
            f"KES {float(order.amount):g} will be refunded to your M-PESA.",
        )
    raise ValueError(f"Unknown order event {event!r}")


def notify_order(
    db: Session, order: BlendOrderModel, event: str, failure_reason: Optional[str] = None,
    kits: int = 1,
) -> bool:
    """Claim, then put it in the inbox as well as on the phone.

    Unlike a streak nudge, an order update is worth finding later: when it
    arrives, what to have ready, whether money is coming back. The push keeps
    its ``order_*`` kind, so tapping it still opens the order.
    """
    # A reschedule can happen more than once; each new window is news.
    key = order.id
    if event == "rescheduled" and order.delivery_window_start:
        key = f"{order.id}:{order.delivery_window_start:%Y-%m-%d}"
    kind = f"order_{event}"
    if not claim(db, order.user_id, kind, key):
        return False
    title, body = order_message(order, event, failure_reason, kits)
    alerts.notify(
        db, order.user_id, AlertType.ORDER_UPDATE, title, body,
        {"kind": kind, "order_id": order.id},
    )
    return True


# ── Streaks and reminders ────────────────────────────────────────────────────


def _days(n: int) -> str:
    return f"{n} blend day" + ("" if n == 1 else "s")


def streak_hit_message(status: StreakStatus) -> Message:
    if status.weeks == 1:
        body = f"{status.days_this_week} of {status.target} done. Your streak starts now: 1 week."
    else:
        body = f"{status.days_this_week} of {status.target} done. That's {status.weeks} weeks in a row."
    return ("Weekly blend target hit", body)


def streak_risk_message(status: StreakStatus) -> Message:
    weeks = "1-week" if status.weeks == 1 else f"{status.weeks}-week"
    return (
        f"Keep your {weeks} streak",
        f"{_days(status.remaining)} to go by Sunday, and {status.days_left} "
        f"day{'s' if status.days_left != 1 else ''} left to do it.",
    )


def reminder_message(slot: str, blend_name: Optional[str], lead_minutes: int) -> Message:
    blend = blend_name or "blend"
    if slot == "pre":
        return (
            f"Training in {lead_minutes} minutes?",
            f"Time for your {blend}. Drink it 30–60 minutes before you start.",
        )
    return (
        "Session done?",
        f"Drink your {blend} within 30 minutes, then log it.",
    )
