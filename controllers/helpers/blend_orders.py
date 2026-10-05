"""What a settled payment does to a blend order.

The counterpart of ``billing.complete_payment`` for a kit rather than a tier.
The caller holds the payment's row lock and has checked it is still PENDING.
Neither function commits.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from controllers.helpers.billing import fail_payment
from controllers.helpers.blend_delivery import delivery_slot
from models.blend_order_model import BlendOrderModel
from models.payment_history_model import PaymentHistoryModel
from utils.enums import BlendOrderStatus, PaymentStatus


def confirm_order(
    db: Session,
    payment: PaymentHistoryModel,
    *,
    receipt: Optional[str],
    now: Optional[datetime] = None,
) -> BlendOrderModel:
    """Mark ``payment`` paid, and queue its order for the slot the cut-off gives."""
    now = now or datetime.utcnow()
    order = db.get(BlendOrderModel, payment.blend_order_id)
    slot = delivery_slot(now)

    order.status = BlendOrderStatus.CONFIRMED
    order.paid_at = now
    order.delivery_window_start = slot.starts_at
    order.delivery_window_end = slot.ends_at

    payment.payment_status = PaymentStatus.COMPLETED
    payment.payment_date = now
    payment.payment_reference = receipt
    return order


def fail_order(db: Session, payment: PaymentHistoryModel, reason: str) -> None:
    fail_payment(payment, reason)
    order = db.get(BlendOrderModel, payment.blend_order_id)
    if order is not None and order.status == BlendOrderStatus.AWAITING_PAYMENT:
        order.status = BlendOrderStatus.PAYMENT_FAILED
