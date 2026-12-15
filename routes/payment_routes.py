from fastapi import APIRouter, Body, Depends, Request
from sqlalchemy.orm import Session
from connect import SessionLocal

from controllers.payment_controller import PaymentController
from schemas.payment_schema import (
    CheckoutRequest,
    PaymentAttemptResponse,
    PaymentGet,
    RetrievePaymentResponse,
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


@router.post("/payments/checkout", response_model=PaymentAttemptResponse)
async def checkout(
    request: CheckoutRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Pay for a tier with M-PESA. Puts a PIN prompt on the given phone.

    Poll /payments/status with the returned payment_id until it is completed
    or failed.
    """
    return await payment_controller.checkout(request, db, current_user)


@router.post("/payments/status", response_model=PaymentAttemptResponse)
async def payment_status(
    request: PaymentGet = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Where a checkout has got to. Checks with M-PESA if the callback is late."""
    return await payment_controller.payment_status(request, db, current_user)


@router.post("/payments/mpesa/callback/{token}", include_in_schema=False)
async def mpesa_callback(
    token: str,
    request: Request,
    db: Session = Depends(get_db_connection),
):
    """Daraja's STK result. Unauthenticated by design — Safaricom calls it.

    The token in the path is MPESA_CALLBACK_TOKEN; see PaymentController for
    why that plus an unexposed CheckoutRequestID is enough.
    """
    try:
        body = await request.json()
    except ValueError:
        body = {}
    return payment_controller.mpesa_callback(token, body if isinstance(body, dict) else {}, db)


@router.post("/payments/history", response_model=RetrievePaymentResponse)
async def get_payment_history(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """The caller's payments, newest first."""
    return payment_controller.get_user_payment_history(db, current_user)


@router.post("/payments/get_by_id", response_model=RetrievePaymentResponse)
async def get_payment(
    payment_data: PaymentGet = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Get specific payment details"""
    return payment_controller.get_payment_by_id(payment_data, db, current_user)
