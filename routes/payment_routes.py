from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session
from connect import SessionLocal

from controllers.payment_controller import PaymentController
from schemas.payment_schema import (
    InitiatePaymentRequest, InitiatePaymentResponse,
    PaymentGet, RetrievePaymentResponse
)
from utils.auth_dependency import get_current_user

router = APIRouter()
payment_controller = PaymentController()

def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@router.post("/payments/initiate", response_model=InitiatePaymentResponse)
async def initiate_payment(
    payment_request: InitiatePaymentRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user)
):
    """
    Initiate payment for subscription.
    Returns checkout URL (Stripe) or payment reference (M-PESA).
    """
    return payment_controller.initiate_payment(payment_request, db, current_user)

# The M-PESA and Stripe confirmation webhooks are deliberately not registered.
#
# Both accepted unsigned requests, and the handler activates a subscription for
# thirty days when the body says COMPLETED. The payment_reference they key on is
# handed to the caller by /payments/initiate, so any account could confirm its
# own payment in two requests. Neither provider is integrated yet — the
# references are still placeholders — so nothing legitimate calls these.
#
# Before re-registering, PaymentController.handle_payment_webhook needs:
#   * M-PESA — validate the Daraja callback against the Safaricom source range
#     and a shared secret; read the amount back from the confirmation, not the body.
#   * Stripe — stripe.Webhook.construct_event(payload, sig_header, endpoint_secret)
#     against the raw request body, which requires taking a Request rather than a
#     parsed model so the bytes stay intact for signature checking.
#   * Both — treat provider payloads as idempotent, keyed on the provider's own
#     event ID, so a replayed confirmation cannot extend a subscription twice.

@router.post("/payments/history/{user_id}", response_model=RetrievePaymentResponse)
async def get_payment_history(
    user_id: str,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user)
):
    """Get all payment history for a user"""
    return payment_controller.get_user_payment_history(user_id, db, current_user)

@router.post("/payments/get_by_id", response_model=RetrievePaymentResponse)
async def get_payment(
    payment_data: PaymentGet = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user)
):
    """Get specific payment details"""
    return payment_controller.get_payment_by_id(payment_data, db, current_user)