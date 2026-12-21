"""Paying with M-PESA: for a tier here, for a blend kit through
BlendOrderController, which shares the prompt and settling below.

The flow, from the app's side:

1. ``checkout`` — the user picks a tier and a phone number. A PENDING payment is
   recorded and Daraja puts a PIN prompt on the phone.
2. ``payment_status`` — the app polls with the payment id. Each poll returns the
   current state; a poll on a payment that has been pending for a while also
   asks Daraja directly, because the callback is not guaranteed to arrive.
3. ``mpesa_callback`` — Daraja reports the result. Usually this settles the
   payment before the app's next poll.

Either the callback or a poll can settle a payment, and they can arrive at the
same moment. Settling takes a row lock and only acts on a PENDING payment, so
whichever comes second finds it already settled and does nothing.

The callback is authenticated by two things an attacker does not have: the
secret token in its URL, and a CheckoutRequestID that matches a pending payment.
The request id is never sent to the app, so even a user who could read their own
traffic could not forge a confirmation of their own payment.
"""

import hmac
import logging
from datetime import datetime, timedelta
from typing import Optional

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from controllers.helpers.billing import (
    complete_payment,
    fail_payment,
    load_subscription,
    tier_of,
    underpaid_reason,
)
from controllers.helpers.blend_notifications import notify_order
from controllers.helpers.blend_orders import confirm_order, fail_order, orders_for
from controllers.meal_plan_share_controller import sync_owner_sharing
from models.blend_order_model import BlendOrderModel
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from schemas.payment_schema import (
    CheckoutRequest,
    PaymentAttemptRead,
    PaymentAttemptResponse,
    PaymentGet,
    PaymentRead,
    RetrievePaymentResponse,
)
from utils import mpesa_client
from utils.enums import PaymentMethod, PaymentStatus
from utils.mpesa_client import MpesaError, MpesaNotConfigured

logger = logging.getLogger(__name__)

# A second checkout inside this window would put a second PIN prompt on top of
# the first. The customer sees two and pays both.
PROMPT_COOLDOWN = timedelta(seconds=75)

# Polls before this only read the row: the callback usually lands first, and
# Daraja answers an early query with "still processing" anyway.
QUERY_AFTER = timedelta(seconds=20)

_ACK = {"ResultCode": 0, "ResultDesc": "Accepted"}


def _error(message: str, code: int) -> JSONResponse:
    return JSONResponse(
        status_code=code,
        content=PaymentAttemptResponse(status="error", message=message, payload="").dict(),
    )


class PaymentController:
    # ------------------------------------------------------------------
    # Checkout
    # ------------------------------------------------------------------

    async def checkout(self, request: CheckoutRequest, db: Session, current_user: dict):
        user_id = str(current_user["user_id"])

        membership = db.get(MembershipModel, str(request.membership_id))
        if membership is None or not membership.is_active:
            return _error("That plan is not available.", status.HTTP_404_NOT_FOUND)

        try:
            phone = mpesa_client.normalize_phone(request.phone_number)
        except ValueError as exc:
            return _error(str(exc), status.HTTP_400_BAD_REQUEST)

        recent = self.pending_prompt(db, user_id)
        if recent is not None:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=PaymentAttemptResponse(
                    status="error",
                    message="A payment prompt is already on your phone. Finish or cancel it first.",
                    payload=self._attempt(db, recent),
                ).model_dump(mode="json"),
            )

        # Daraja takes whole shillings.
        amount = int(round(float(membership.membership_price)))
        payment = PaymentHistoryModel(
            user_id=user_id,
            membership_id=str(membership.id),
            payment_method=PaymentMethod.MPESA,
            payment_status=PaymentStatus.PENDING,
            amount=amount,
            currency="KES",
            payment_metadata={"phone": mpesa_client.mask_phone(phone)},
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        push = await self.push_prompt(db, payment, phone, tier_of(membership).capitalize())
        if isinstance(push, JSONResponse):
            return push

        return PaymentAttemptResponse(
            status="success",
            message=push.customer_message,
            payload=self._attempt(db, payment),
        )

    # ------------------------------------------------------------------
    # Shared by every checkout — a tier here, a blend kit in
    # BlendOrderController.
    # ------------------------------------------------------------------

    @staticmethod
    def pending_prompt(db: Session, user_id: str) -> Optional[PaymentHistoryModel]:
        """A prompt still on the user's phone, whatever it was paying for."""
        return (
            db.query(PaymentHistoryModel)
            .filter(
                PaymentHistoryModel.user_id == user_id,
                PaymentHistoryModel.payment_status == PaymentStatus.PENDING,
                PaymentHistoryModel.created_at >= datetime.utcnow() - PROMPT_COOLDOWN,
            )
            .first()
        )

    @staticmethod
    async def push_prompt(db: Session, payment: PaymentHistoryModel, phone: str, description: str):
        """Send the PIN prompt for a committed PENDING ``payment``.

        Returns Daraja's push result, or the error response to send — in which
        case the payment has already been failed and committed.
        """
        try:
            push = await mpesa_client.stk_push(
                phone=phone,
                amount=int(payment.amount),
                account_reference="UTAKULA",
                description=description,
            )
        except MpesaNotConfigured as exc:
            logger.error("Checkout attempted without M-PESA configured: %s", exc)
            fail_payment(payment, "Payments are not configured")
            db.commit()
            return _error("Payments are not available right now.", status.HTTP_503_SERVICE_UNAVAILABLE)
        except (MpesaError, Exception) as exc:
            logger.exception("STK push failed for payment %s", payment.id)
            fail_payment(payment, str(exc))
            db.commit()
            message = str(exc) if isinstance(exc, MpesaError) else "M-PESA could not be reached. Try again."
            return _error(message, status.HTTP_502_BAD_GATEWAY)

        payment.provider_request_id = push.checkout_request_id
        payment.payment_metadata = {
            **(payment.payment_metadata or {}),
            "merchant_request_id": push.merchant_request_id,
        }
        db.commit()
        return push

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    async def payment_status(self, request: PaymentGet, db: Session, current_user: dict):
        payment = self._own_payment(db, request.payment_id, current_user)
        if payment is None:
            return _error("Payment not found.", status.HTTP_404_NOT_FOUND)

        if (
            payment.payment_status == PaymentStatus.PENDING
            and payment.provider_request_id
            and datetime.utcnow() - payment.created_at >= QUERY_AFTER
        ):
            await self.reconcile(db, payment)

        db.refresh(payment)
        return PaymentAttemptResponse(
            status="success",
            message=self._status_message(payment),
            payload=self._attempt(db, payment),
        )

    async def reconcile(self, db: Session, payment: PaymentHistoryModel) -> None:
        """Ask Daraja how a pending payment ended, and settle it if it has."""
        try:
            result = await mpesa_client.stk_query(payment.provider_request_id)
        except Exception:
            # A failed check is not a failed payment. The next poll tries again.
            logger.warning("STK query failed for payment %s", payment.id, exc_info=True)
            return

        if result.pending:
            return

        # The query does not carry the receipt; the callback fills it in if it
        # arrives later.
        self._settle(
            db,
            payment.provider_request_id,
            succeeded=result.result_code == 0,
            reason=result.result_desc,
            receipt=None,
            amount=None,
            source="query",
        )

    # ------------------------------------------------------------------
    # Callback
    # ------------------------------------------------------------------

    def mpesa_callback(self, token: str, body: dict, db: Session):
        try:
            expected = mpesa_client.load_config().callback_token
        except MpesaNotConfigured:
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not Found"})

        if not hmac.compare_digest(token.encode(), expected.encode()):
            logger.warning("M-PESA callback with a wrong token")
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not Found"})

        try:
            callback = mpesa_client.parse_stk_callback(body)
        except ValueError:
            logger.warning("Unreadable M-PESA callback: %s", str(body)[:500])
            return _ACK

        self._settle(
            db,
            callback.checkout_request_id,
            succeeded=callback.succeeded,
            reason=callback.result_desc,
            receipt=callback.receipt,
            amount=callback.amount,
            source="callback",
        )
        # Safaricom only needs to know we received it. Anything but an
        # acknowledgement gets the callback retried, which settling already
        # tolerates but which helps nobody.
        return _ACK

    # ------------------------------------------------------------------
    # Settling
    # ------------------------------------------------------------------

    def _settle(
        self,
        db: Session,
        checkout_request_id: str,
        *,
        succeeded: bool,
        reason: str,
        receipt: Optional[str],
        amount: Optional[float],
        source: str,
    ) -> None:
        payment = (
            db.query(PaymentHistoryModel)
            .filter(PaymentHistoryModel.provider_request_id == checkout_request_id)
            .with_for_update()
            .first()
        )
        if payment is None:
            logger.warning("M-PESA %s for an unknown request %s", source, checkout_request_id)
            db.rollback()
            return

        if payment.payment_status != PaymentStatus.PENDING:
            # Already settled by the other path. The query path cannot see the
            # receipt, so a callback arriving after it still has one thing to add.
            if (
                succeeded
                and receipt
                and payment.payment_status == PaymentStatus.COMPLETED
                and not payment.payment_reference
            ):
                payment.payment_reference = receipt
                subscription = load_subscription(db, payment.user_id)
                if subscription is not None and str(subscription.id) == str(payment.subscription_id):
                    subscription.payment_reference = receipt
                db.commit()
            else:
                db.rollback()
            return

        for_order = payment.blend_order_id is not None or payment.basket_id is not None

        if succeeded and amount is not None and amount + 0.001 < float(payment.amount):
            logger.critical(
                "M-PESA paid %s against payment %s of %s — refusing to grant",
                amount, payment.id, payment.amount,
            )
            reason = underpaid_reason(amount, float(payment.amount))
            if for_order:
                fail_order(db, payment, reason)
            else:
                fail_payment(payment, reason)
            db.commit()
            if for_order:
                self._notify_order(db, payment, "payment_failed")
            return

        if succeeded:
            if for_order:
                confirm_order(db, payment, receipt=receipt)
            else:
                complete_payment(db, payment, receipt=receipt)
            logger.info("Payment %s completed via %s", payment.id, source)
        else:
            if for_order:
                fail_order(db, payment, reason)
            else:
                fail_payment(payment, reason)
            logger.info("Payment %s failed via %s: %s", payment.id, source, reason)
        db.commit()

        # After the commit: a push is a courtesy, and the payment is settled
        # whether or not it is delivered.
        if for_order:
            self._notify_order(db, payment, "confirmed" if succeeded else "payment_failed")
        elif succeeded:
            # A renewal resumes sharing; a move to a smaller tier can pause it.
            sync_owner_sharing(db, payment.user_id)

    @staticmethod
    def _notify_order(db: Session, payment: PaymentHistoryModel, event: str) -> None:
        # One message per payment: a cart of kits is told once, about its first kit.
        orders = orders_for(db, payment)
        if orders:
            notify_order(db, orders[0], event, failure_reason=payment.failure_reason, kits=len(orders))

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------

    def get_user_payment_history(self, db: Session, current_user: dict):
        try:
            payments = (
                db.query(PaymentHistoryModel)
                .filter(PaymentHistoryModel.user_id == str(current_user["user_id"]))
                .order_by(PaymentHistoryModel.created_at.desc())
                .all()
            )
            return RetrievePaymentResponse(
                status="success",
                message="User payment history",
                payload=[PaymentRead.model_validate(p) for p in payments],
            )
        except Exception:
            logger.exception("Error retrieving payment history")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=RetrievePaymentResponse(
                    status="error", message="Error retrieving payment history", payload=""
                ).dict(),
            )

    def get_payment_by_id(self, payment_data: PaymentGet, db: Session, current_user: dict):
        payment = self._own_payment(db, payment_data.payment_id, current_user)
        # "Not yours" and "does not exist" answer identically, so payment ids
        # cannot be probed for existence.
        if payment is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=RetrievePaymentResponse(
                    status="error", message="Payment not found", payload=""
                ).dict(),
            )
        return RetrievePaymentResponse(
            status="success",
            message="Payment details",
            payload=PaymentRead.model_validate(payment),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _own_payment(db: Session, payment_id, current_user: dict) -> Optional[PaymentHistoryModel]:
        payment = db.get(PaymentHistoryModel, str(payment_id))
        if payment is None or str(payment.user_id) != str(current_user["user_id"]):
            return None
        return payment

    @staticmethod
    def _attempt(db: Session, payment: PaymentHistoryModel) -> PaymentAttemptRead:
        membership = db.get(MembershipModel, payment.membership_id) if payment.membership_id else None
        end = None
        if membership is not None and payment.payment_status == PaymentStatus.COMPLETED:
            subscription = load_subscription(db, payment.user_id)
            end = subscription.subscription_end_date if subscription else None

        return PaymentAttemptRead(
            payment_id=str(payment.id),
            payment_status=payment.payment_status,
            amount=float(payment.amount),
            currency=payment.currency,
            membership_id=str(payment.membership_id) if payment.membership_id else None,
            membership_name=membership.membership_name if membership else "",
            tier=tier_of(membership),
            receipt=payment.payment_reference,
            failure_reason=payment.failure_reason,
            subscription_end_date=end,
            created_at=payment.created_at,
            payment_date=payment.payment_date,
        )

    @staticmethod
    def _status_message(payment: PaymentHistoryModel) -> str:
        if payment.payment_status == PaymentStatus.COMPLETED:
            return "Payment received. Your plan is active."
        if payment.payment_status == PaymentStatus.FAILED:
            return payment.failure_reason or "The payment did not go through."
        return "Waiting for you to enter your M-PESA PIN."
