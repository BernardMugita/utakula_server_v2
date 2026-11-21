"""Ordering a blend as a kit: a sealed container, one measured dose, a card.

The flow mirrors a tier checkout and shares its machinery:

1. ``quote``: what the kit would contain for this athlete, what they buy
   fresh, the price, and when it would arrive if paid now. Read-only.
2. ``checkout``: snapshots that kit onto an order, records a PENDING payment
   against it, and puts the M-PESA prompt on the phone.
3. ``get_order``: the app polls. A late callback is covered by the same
   Daraja query a tier checkout uses.

Payment confirmation (callback or poll, in PaymentController._settle) is what
moves an order to CONFIRMED and fixes its delivery window. From there an admin
walks it through dispatch and delivery.

The dose is never taken from the client. It is re-derived from the athlete
profile by the same engine that prescribes and logs, so the kit that is packed
is the one that would be prescribed, allergy swaps included.
"""

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from controllers.athlete_controller import AthleteController
from controllers.helpers.blend_delivery import (
    closed_because,
    delivery_slot,
    describe,
    describe_window,
    slot_on,
    statutory_holidays,
    to_local,
)
from controllers.helpers.blend_kit import Kit, pack_kit
from controllers.helpers.blend_notifications import notify_order
from controllers.helpers.blend_orders import admin_holidays
from controllers.helpers.feature_access import is_admin
from controllers.payment_controller import QUERY_AFTER, PaymentController
from models.blend_order_model import BlendOrderModel
from models.delivery_holiday_model import DeliveryHolidayModel
from models.food_model import FoodModel
from models.payment_history_model import PaymentHistoryModel
from schemas.blend_order_schema import (
    AdminBlendOrderStatusRequest,
    AdminHolidayRequest,
    AdminRemoveHolidayRequest,
    AdminSetKitPriceRequest,
    BlendOrderCheckoutRequest,
    BlendOrderGet,
    BlendOrderQuoteRequest,
)
from utils import mpesa_client
from utils.enums import BlendOrderStatus, PaymentMethod, PaymentStatus

logger = logging.getLogger(__name__)

# Where an admin may move an order, from where. Payment moves it out of
# AWAITING_PAYMENT; nobody does that by hand.
_TRANSITIONS = {
    BlendOrderStatus.CONFIRMED: {BlendOrderStatus.OUT_FOR_DELIVERY, BlendOrderStatus.CANCELLED},
    BlendOrderStatus.OUT_FOR_DELIVERY: {BlendOrderStatus.DELIVERED, BlendOrderStatus.CANCELLED},
}

# Paid and not yet in the customer's hands: the packing and delivery queue.
_OPEN = (BlendOrderStatus.CONFIRMED, BlendOrderStatus.OUT_FOR_DELIVERY)


def ordering_open(role: Optional[str] = None) -> bool:
    """Whether a new kit may be quoted or bought.

    Off until deliveries can be fulfilled: set ``BLEND_ORDERS_ENABLED=true`` to
    open it. Admins are let through regardless, so the flow can be tried end to
    end before customers see it. Orders already placed are unaffected: they can
    still be read, paid for and walked through delivery.
    """
    if is_admin(role):
        return True
    return os.getenv("BLEND_ORDERS_ENABLED", "").strip().lower() in ("1", "true", "yes")


def _coming_soon() -> JSONResponse:
    return _failure(
        "Ordering a kit is coming soon. Until then, the card tells you how to make it yourself.",
        status.HTTP_403_FORBIDDEN,
        payload={"coming_soon": True},
    )


def _failure(message: str, code: int, payload=None) -> JSONResponse:
    return JSONResponse(
        status_code=code,
        content={"status": "error", "message": message, "payload": payload},
    )


@dataclass
class _Prepared:
    blend: FoodModel
    serving: Any  # athlete_controller.Serving
    kit: Kit


class BlendOrderController:
    def __init__(self):
        # Composition, not inheritance: ordering uses the prescription engine
        # and the M-PESA flow, and is neither of them.
        self.athlete = AthleteController()
        self.payments = PaymentController()

    # ── Building the kit ─────────────────────────────────────────────────────

    def _prepare(self, db: Session, request: BlendOrderQuoteRequest, user_id: str):
        """Size the blend for this athlete and split it into a kit.

        Returns ``_Prepared``, or the JSONResponse explaining why not.
        """
        blend = self.athlete._load_blend(db, food_id=request.blend_food_id)
        if blend is None:
            return _failure("That blend was not found.", status.HTTP_404_NOT_FOUND)
        if blend.kit_price is None:
            return _failure(
                f"{blend.name} is not available to order yet.", status.HTTP_409_CONFLICT
            )

        override = request.session_duration.value if request.session_duration else None
        inputs = self.athlete._gather_inputs(db, user_id, override)
        serving = self.athlete._build_serving(db, blend, request.slot.value, inputs)
        if isinstance(serving, JSONResponse):
            return serving

        kit = pack_kit(blend.name, serving.slot, serving.ingredients, serving.warnings)
        if not kit.packed:
            # Possible once allergy swaps replace every dry ingredient with
            # fresh ones. A box holding only a card is not a product.
            return _failure(
                f"For you, everything in {blend.name} is fresh produce, so there is "
                "nothing for us to pack. Make it at home from your prescription instead.",
                status.HTTP_409_CONFLICT,
            )

        return _Prepared(blend=blend, serving=serving, kit=kit)

    # ── Quote ────────────────────────────────────────────────────────────────

    def quote(self, db: Session, request: BlendOrderQuoteRequest, current_user: dict):
        if not ordering_open(current_user.get("role")):
            return _coming_soon()
        try:
            prepared = self._prepare(db, request, current_user["user_id"])
            if isinstance(prepared, JSONResponse):
                return prepared

            blend, serving, kit = prepared.blend, prepared.serving, prepared.kit
            now = datetime.utcnow()
            slot = delivery_slot(now, admin_holidays(db, now))
            return {
                "status": "success",
                "message": f"Your {blend.name} kit.",
                "payload": {
                    "blend_food_id": blend.id,
                    "blend_name": blend.name,
                    "slot": serving.slot,
                    "scale": serving.scale,
                    "total_kcal": serving.kcal,
                    "macros": serving.macros,
                    "packed_items": kit.packed,
                    "buy_fresh": kit.buy_fresh,
                    "instructions": kit.instructions,
                    "warnings": serving.warnings,
                    "shake_ml": kit.shake_ml,
                    "container_ml": kit.container_ml,
                    "amount": float(blend.kit_price),
                    "currency": "KES",
                    "delivery_estimate": describe(slot),
                    # Shown before paying, so a Saturday-afternoon order is not
                    # a surprise on Monday.
                    "delivery_delayed": slot.delayed,
                    "delivery_delay_note": slot.delay_reason,
                },
            }
        except Exception as e:
            logger.error(f"Error in blend order quote: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR)

    # ── Checkout ─────────────────────────────────────────────────────────────

    async def checkout(
        self, db: Session, request: BlendOrderCheckoutRequest, current_user: dict
    ):
        if not ordering_open(current_user.get("role")):
            return _coming_soon()
        user_id = str(current_user["user_id"])

        try:
            phone = mpesa_client.normalize_phone(request.phone_number)
            contact = (
                mpesa_client.normalize_phone(request.contact_phone)
                if request.contact_phone
                else phone
            )
        except ValueError as exc:
            return _failure(str(exc), status.HTTP_400_BAD_REQUEST)

        if self.payments.pending_prompt(db, user_id) is not None:
            return _failure(
                "A payment prompt is already on your phone. Finish or cancel it first.",
                status.HTTP_409_CONFLICT,
            )

        prepared = self._prepare(db, request, user_id)
        if isinstance(prepared, JSONResponse):
            return prepared
        blend, serving, kit = prepared.blend, prepared.serving, prepared.kit

        # Daraja takes whole shillings.
        amount = int(round(float(blend.kit_price)))
        order = BlendOrderModel(
            user_id=user_id,
            blend_food_id=blend.id,
            status=BlendOrderStatus.AWAITING_PAYMENT,
            blend_name=blend.name,
            slot=serving.slot,
            scale=serving.scale,
            kcal=serving.kcal,
            macros=serving.macros,
            packed_items=kit.packed,
            buy_fresh=kit.buy_fresh,
            instructions=kit.instructions,
            warnings=list(serving.warnings),
            container_ml=kit.container_ml,
            amount=amount,
            currency="KES",
            delivery_address=request.delivery_address.strip(),
            delivery_notes=(request.delivery_notes or "").strip() or None,
            contact_phone=contact,
        )
        db.add(order)
        db.flush()

        payment = PaymentHistoryModel(
            user_id=user_id,
            blend_order_id=order.id,
            payment_method=PaymentMethod.MPESA,
            payment_status=PaymentStatus.PENDING,
            amount=amount,
            currency="KES",
            payment_metadata={"phone": mpesa_client.mask_phone(phone)},
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        push = await self.payments.push_prompt(db, payment, phone, blend.name)
        if isinstance(push, JSONResponse):
            order.status = BlendOrderStatus.PAYMENT_FAILED
            db.commit()
            return push

        db.refresh(order)
        return {
            "status": "success",
            "message": push.customer_message,
            "payload": self._payload(order, payment),
        }

    # ── Reading ──────────────────────────────────────────────────────────────

    async def get_order(self, db: Session, request: BlendOrderGet, current_user: dict):
        order = db.get(BlendOrderModel, request.order_id)
        # "Not yours" and "does not exist" answer the same.
        if order is None or str(order.user_id) != str(current_user["user_id"]):
            return _failure("Order not found.", status.HTTP_404_NOT_FOUND)

        payment = self._payment_for(db, order.id)
        if (
            payment is not None
            and payment.payment_status == PaymentStatus.PENDING
            and payment.provider_request_id
            and datetime.utcnow() - payment.created_at >= QUERY_AFTER
        ):
            await self.payments.reconcile(db, payment)
            db.refresh(order)
            db.refresh(payment)

        return {
            "status": "success",
            "message": self._status_message(order, payment),
            "payload": self._payload(order, payment),
        }

    def list_orders(self, db: Session, current_user: dict):
        try:
            orders = (
                db.query(BlendOrderModel)
                .filter(BlendOrderModel.user_id == str(current_user["user_id"]))
                .order_by(BlendOrderModel.created_at.desc())
                .limit(50)
                .all()
            )
            payments = self._payments_for(db, [o.id for o in orders])
            return {
                "status": "success",
                "message": "Blend orders retrieved successfully.",
                "payload": [self._payload(o, payments.get(o.id)) for o in orders],
            }
        except Exception as e:
            logger.error(f"Error in list_orders: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR, payload=[])

    # ── Administration ───────────────────────────────────────────────────────

    def admin_queue(self, db: Session, current_user: dict):
        """Paid orders not yet delivered, in the order they are due."""
        try:
            orders = (
                db.query(BlendOrderModel)
                .filter(BlendOrderModel.status.in_(_OPEN))
                .order_by(
                    BlendOrderModel.delivery_window_start.asc(),
                    BlendOrderModel.paid_at.asc(),
                )
                .all()
            )
            payments = self._payments_for(db, [o.id for o in orders])
            return {
                "status": "success",
                "message": f"{len(orders)} open order(s).",
                "payload": [self._payload(o, payments.get(o.id)) for o in orders],
            }
        except Exception as e:
            logger.error(f"Error in admin_queue: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR, payload=[])

    def admin_update_status(
        self, db: Session, request: AdminBlendOrderStatusRequest, current_user: dict
    ):
        try:
            order = (
                db.query(BlendOrderModel)
                .filter(BlendOrderModel.id == request.order_id)
                .with_for_update()
                .first()
            )
            if order is None:
                db.rollback()
                return _failure("Order not found.", status.HTTP_404_NOT_FOUND)

            if request.status not in _TRANSITIONS.get(order.status, set()):
                db.rollback()
                return _failure(
                    f"An order that is {order.status.value} cannot be moved to "
                    f"{request.status.value}.",
                    status.HTTP_409_CONFLICT,
                )

            now = datetime.utcnow()
            if request.status == BlendOrderStatus.OUT_FOR_DELIVERY:
                order.dispatched_at = now
            elif request.status == BlendOrderStatus.DELIVERED:
                order.delivered_at = now
            elif request.status == BlendOrderStatus.CANCELLED:
                order.cancelled_at = now
                order.cancellation_reason = request.reason
            order.status = request.status
            db.commit()
            notify_order(db, order, order.status.value)

            message = f"Order moved to {order.status.value}."
            if order.status == BlendOrderStatus.CANCELLED:
                # Nothing here reverses an M-PESA payment.
                message += " The customer paid; refund them through M-PESA."
            return {
                "status": "success",
                "message": message,
                "payload": self._payload(order, self._payment_for(db, order.id)),
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_update_status: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR)

    def admin_set_price(
        self, db: Session, request: AdminSetKitPriceRequest, current_user: dict
    ):
        try:
            blend = self.athlete._load_blend(db, food_id=request.blend_food_id)
            if blend is None:
                return _failure("That blend was not found.", status.HTTP_404_NOT_FOUND)

            # Orders already placed keep the amount they were charged.
            blend.kit_price = request.kit_price
            db.commit()
            message = (
                f"{blend.name} kits now cost KES {request.kit_price}."
                if request.kit_price is not None
                else f"{blend.name} is no longer on sale."
            )
            return {
                "status": "success",
                "message": message,
                "payload": {"blend_food_id": blend.id, "kit_price": request.kit_price},
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_set_price: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR)

    # ── Holidays ─────────────────────────────────────────────────────────────

    def admin_list_holidays(self, db: Session, current_user: dict):
        """Every no-delivery day in the next year: computed and admin-entered."""
        now = datetime.utcnow()
        today = to_local(now).date()
        horizon = today + timedelta(days=365)
        days = {
            day: (name, "statutory")
            for year in (today.year, today.year + 1)
            for day, name in statutory_holidays(year).items()
            if today <= day <= horizon
        }
        for day, name in admin_holidays(db, now).items():
            if day >= today:
                days[day] = (name, "admin")
        return {
            "status": "success",
            "message": "Upcoming delivery holidays. Sundays are always closed.",
            "payload": [
                {"date": day.isoformat(), "name": name, "source": source}
                for day, (name, source) in sorted(days.items())
            ],
        }

    def admin_add_holiday(self, db: Session, request: AdminHolidayRequest, current_user: dict):
        """Close a day to deliveries, and move every kit already due on it."""
        try:
            now = datetime.utcnow()
            today = to_local(now).date()
            if request.holiday_date < today:
                return _failure("That date has passed.", status.HTTP_400_BAD_REQUEST)
            already = closed_because(request.holiday_date, admin_holidays(db, now))
            if already:
                return _failure(
                    f"{request.holiday_date:%a %d %b} is already closed ({already}).",
                    status.HTTP_409_CONFLICT,
                )

            db.add(DeliveryHolidayModel(holiday_date=request.holiday_date, name=request.name.strip()))
            db.flush()
            moved = self._reschedule_from(db, request.holiday_date, now)
            db.commit()

            for order in moved:
                notify_order(db, order, "rescheduled")
            return {
                "status": "success",
                "message": f"No deliveries on {request.holiday_date:%a %d %b}. "
                           f"{len(moved)} order(s) moved and their customers told.",
                "payload": [order.id for order in moved],
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_add_holiday: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR)

    def admin_remove_holiday(self, db: Session, request: AdminRemoveHolidayRequest, current_user: dict):
        """Reopen an admin-entered day. Orders already moved off it stay moved."""
        try:
            row = (
                db.query(DeliveryHolidayModel)
                .filter(DeliveryHolidayModel.holiday_date == request.holiday_date)
                .first()
            )
            if row is None:
                return _failure(
                    "No admin holiday on that date. Statutory holidays cannot be removed.",
                    status.HTTP_404_NOT_FOUND,
                )
            db.delete(row)
            db.commit()
            return {"status": "success", "message": "Holiday removed.", "payload": None}
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_remove_holiday: {e}", exc_info=True)
            return _failure(str(e), status.HTTP_500_INTERNAL_SERVER_ERROR)

    @staticmethod
    def _reschedule_from(db: Session, closed_day, now: datetime) -> list:
        """Move confirmed orders due on ``closed_day`` to the next delivery day.

        Orders already out for delivery are left alone: the van has them, and
        what happens next is a call for whoever is driving it.
        """
        extra = admin_holidays(db, now)
        due = slot_on(closed_day)  # the window it had, ignoring the new holiday
        orders = (
            db.query(BlendOrderModel)
            .filter(
                BlendOrderModel.status == BlendOrderStatus.CONFIRMED,
                BlendOrderModel.delivery_window_start == due.starts_at,
            )
            .with_for_update()
            .all()
        )
        slot = slot_on(closed_day, extra)
        moved = []
        for order in orders:
            order.delivery_window_start = slot.starts_at
            order.delivery_window_end = slot.ends_at
            order.delivery_delay_reason = slot.delay_reason
            moved.append(order)
        return moved

    # ── Helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _payment_for(db: Session, order_id: str) -> Optional[PaymentHistoryModel]:
        order = db.get(BlendOrderModel, order_id)
        condition = PaymentHistoryModel.blend_order_id == order_id
        if order is not None and order.basket_id:
            # A kit bought in a cart is paid for by its basket's payment.
            condition = PaymentHistoryModel.basket_id == order.basket_id
        return (
            db.query(PaymentHistoryModel)
            .filter(condition)
            .order_by(PaymentHistoryModel.created_at.desc())
            .first()
        )

    @staticmethod
    def _payments_for(db: Session, order_ids) -> Dict[str, PaymentHistoryModel]:
        if not order_ids:
            return {}
        order_ids = list(order_ids)
        rows = (
            db.query(PaymentHistoryModel)
            .filter(PaymentHistoryModel.blend_order_id.in_(order_ids))
            .order_by(PaymentHistoryModel.created_at.asc())
            .all()
        )
        # Ascending, so the newest attempt for each order wins.
        found = {row.blend_order_id: row for row in rows}
        baskets = {
            o.id: o.basket_id
            for o in db.query(BlendOrderModel).filter(
                BlendOrderModel.id.in_(order_ids), BlendOrderModel.basket_id.isnot(None)
            )
        }
        if baskets:
            by_basket = {
                row.basket_id: row
                for row in db.query(PaymentHistoryModel)
                .filter(PaymentHistoryModel.basket_id.in_(set(baskets.values())))
                .order_by(PaymentHistoryModel.created_at.asc())
            }
            for order_id, basket_id in baskets.items():
                if basket_id in by_basket:
                    found[order_id] = by_basket[basket_id]
        return found

    @staticmethod
    def _payload(order: BlendOrderModel, payment: Optional[PaymentHistoryModel]) -> Dict[str, Any]:
        def local(dt):
            return to_local(dt).isoformat() if dt else None

        label = None
        if order.delivery_window_start is not None:
            label = describe_window(order.delivery_window_start)

        return {
            "order_id": order.id,
            "status": order.status.value,
            "blend_food_id": order.blend_food_id,
            "blend_name": order.blend_name,
            "slot": order.slot,
            "scale": order.scale,
            "total_kcal": order.kcal,
            "macros": order.macros,
            "packed_items": order.packed_items,
            "buy_fresh": order.buy_fresh,
            "instructions": order.instructions,
            "warnings": order.warnings or [],
            "container_ml": order.container_ml,
            "amount": float(order.amount),
            "currency": order.currency,
            "delivery_address": order.delivery_address,
            "delivery_notes": order.delivery_notes,
            "contact_phone": order.contact_phone,
            "delivery_window_start": local(order.delivery_window_start),
            "delivery_window_end": local(order.delivery_window_end),
            "delivery_label": label,
            "delivery_delay_reason": order.delivery_delay_reason,
            "paid_at": local(order.paid_at),
            "dispatched_at": local(order.dispatched_at),
            "delivered_at": local(order.delivered_at),
            "cancellation_reason": order.cancellation_reason,
            "created_at": local(order.created_at),
            "payment": (
                {
                    "payment_id": payment.id,
                    "payment_status": payment.payment_status.value,
                    "receipt": payment.payment_reference,
                    "failure_reason": payment.failure_reason,
                }
                if payment is not None
                else None
            ),
        }

    @staticmethod
    def _status_message(order: BlendOrderModel, payment: Optional[PaymentHistoryModel]) -> str:
        if order.status == BlendOrderStatus.AWAITING_PAYMENT:
            return "Waiting for you to enter your M-PESA PIN."
        if order.status == BlendOrderStatus.PAYMENT_FAILED:
            return (payment.failure_reason if payment else None) or "The payment did not go through."
        if order.status == BlendOrderStatus.CONFIRMED:
            delay = f"{order.delivery_delay_reason} " if order.delivery_delay_reason else ""
            return f"Paid. {delay}Your kit arrives {describe_window(order.delivery_window_start)}."
        if order.status == BlendOrderStatus.OUT_FOR_DELIVERY:
            return "Your kit is on its way."
        if order.status == BlendOrderStatus.DELIVERED:
            return "Delivered. Remember to pick up the fresh ingredients."
        return "This order was cancelled."
