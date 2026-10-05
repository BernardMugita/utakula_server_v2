from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session
from connect import SessionLocal

from controllers.subscription_controller import SubscriptionController
from utils.auth_dependency import get_current_user, require_internal_key
from schemas.subscription_schema import (
    StartTrialRequest, SubscriptionCancel,
    SubscriptionStatusResponse, CreateSubscriptionResponse, RetrieveSubscriptionResponse,
    CancelSubscriptionResponse
)

router = APIRouter()
subscription_controller = SubscriptionController()

def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# There is no /subscriptions/upgrade. Changing tier is a purchase and goes
# through /payments/checkout; the old endpoint switched any subscription to any
# tier for free.


@router.post("/subscriptions/check_status", response_model=SubscriptionStatusResponse)
async def check_subscription_status(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """The caller's tier and what each paid feature allows.

    Call on app launch, on resume, and after a payment completes.
    """
    return subscription_controller.check_subscription_status(db, current_user)


@router.post("/subscriptions/start_trial", response_model=CreateSubscriptionResponse)
async def start_trial(
    request: StartTrialRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Start the caller's one free trial, of the tier they choose."""
    return subscription_controller.start_trial(request, db, current_user)


@router.post("/subscriptions/get_user_subscription", response_model=RetrieveSubscriptionResponse)
async def get_user_subscription(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """The caller's subscription in full."""
    return subscription_controller.get_user_subscription(db, current_user)


@router.post("/subscriptions/cancel", response_model=CancelSubscriptionResponse)
async def cancel_subscription(
    request: SubscriptionCancel = Body(default=SubscriptionCancel()),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Stop renewal. The caller keeps their plan until the end of the period."""
    return subscription_controller.cancel_subscription(request, db, current_user)


@router.post(
    "/subscriptions/process_expiry",
    dependencies=[Depends(require_internal_key)],
)
async def process_subscription_expiry(
    db: Session = Depends(get_db_connection)
):
    """
    Background cron job endpoint.
    Checks and updates expired subscriptions daily.

    Requires an X-Internal-Key header matching INTERNAL_API_KEY. This rewrites
    the status of every expired subscription, so it must not be reachable by an
    ordinary caller.
    """
    return subscription_controller.process_subscription_expiry(db)
