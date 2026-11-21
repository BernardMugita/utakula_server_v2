"""What a settled payment does to a blend order.

The counterpart of ``billing.complete_payment`` for a kit rather than a tier.
The caller holds the payment's row lock and has checked it is still PENDING.
Neither function commits.
"""

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from controllers.helpers.billing import fail_payment
from controllers.helpers.blend_delivery import delivery_slot, to_local
from models.blend_order_model import BlendOrderModel
from models.delivery_holiday_model import DeliveryHolidayModel
from models.payment_history_model import PaymentHistoryModel
from utils.enums import BlendOrderStatus, PaymentStatus


def admin_holidays(db: Session, now: Optional[datetime] = None) -> Dict[date, str]:
    """The admin-entered holidays from today on, for ``delivery_slot``."""
    today = to_local(now or datetime.utcnow()).date()
    rows = (
        db.query(DeliveryHolidayModel)
        .filter(DeliveryHolidayModel.holiday_date >= today - timedelta(days=1))
        .all()
    )
    return {row.holiday_date: row.name for row in rows}


def orders_for(db: Session, payment: PaymentHistoryModel) -> List[BlendOrderModel]:
    """The kits a payment pays for: its one order, or every order in its basket."""
    if payment.basket_id:
        return (
            db.query(BlendOrderModel)
            .filter(BlendOrderModel.basket_id == payment.basket_id)
            .order_by(BlendOrderModel.created_at, BlendOrderModel.id)
            .all()
        )
    order = db.get(BlendOrderModel, payment.blend_order_id) if payment.blend_order_id else None
    return [order] if order is not None else []


def confirm_order(
    db: Session,
    payment: PaymentHistoryModel,
    *,
    receipt: Optional[str],
    now: Optional[datetime] = None,
) -> Optional[BlendOrderModel]:
    """Mark ``payment`` paid, and queue its kits for the slot the cut-off gives.

    Every kit in a basket gets the same slot: they arrive together. Returns the
    order, or a basket's first; ``orders_for`` has them all.
    """
    now = now or datetime.utcnow()
    slot = delivery_slot(now, admin_holidays(db, now))
    orders = orders_for(db, payment)
    for order in orders:
        order.status = BlendOrderStatus.CONFIRMED
        order.paid_at = now
        order.delivery_window_start = slot.starts_at
        order.delivery_window_end = slot.ends_at
        order.delivery_delay_reason = slot.delay_reason

    payment.payment_status = PaymentStatus.COMPLETED
    payment.payment_date = now
    payment.payment_reference = receipt
    return orders[0] if orders else None


def fail_order(db: Session, payment: PaymentHistoryModel, reason: str) -> None:
    fail_payment(payment, reason)
    for order in orders_for(db, payment):
        if order.status == BlendOrderStatus.AWAITING_PAYMENT:
            order.status = BlendOrderStatus.PAYMENT_FAILED
