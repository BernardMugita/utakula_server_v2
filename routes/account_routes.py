"""The website's user dashboard: the caller's plan, goals and blends.

Every route needs an app login and acts only on the caller's own records.
Renewing puts a PIN prompt on a phone, so it is rate limited like the shop's
checkout.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.account_controller import AccountController
from schemas.account_schema import (
    AccountAi,
    AccountBlends,
    AccountGoals,
    AccountMeals,
    AccountPantry,
    AccountSubscription,
    CancelRequest,
    DietaryNeedsRead,
    DietaryNeedsUpdate,
    GoalsUpdate,
    PaymentProgress,
    RenewRequest,
)
from utils.auth_dependency import get_current_user
from utils.rate_limit import RateLimit

router = APIRouter(prefix="/account", tags=["Account"])
account = AccountController()

renew_limit = RateLimit("account:renew", max_requests=5, window_seconds=600)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/subscription", response_model=AccountSubscription)
def subscription(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """Plan, dates, what it unlocks, the plans on offer and recent payments."""
    return account.subscription(db, current_user)


@router.post("/subscription/cancel", response_model=AccountSubscription)
def cancel(request: CancelRequest, db: Session = Depends(get_db_connection),
           current_user: dict = Depends(get_current_user)):
    """Stop renewal. The plan runs to its end date."""
    return account.cancel(request, db, current_user)


@router.post("/subscription/renew", response_model=PaymentProgress, dependencies=[Depends(renew_limit)])
async def renew(request: RenewRequest, db: Session = Depends(get_db_connection),
                current_user: dict = Depends(get_current_user)):
    """Pay for a plan with M-PESA. Poll /account/payments/{id} until it settles."""
    return await account.renew(request, db, current_user)


@router.get("/payments/{payment_id}", response_model=PaymentProgress)
async def payment(payment_id: str, db: Session = Depends(get_db_connection),
                  current_user: dict = Depends(get_current_user)):
    return await account.payment(payment_id, db, current_user)


@router.get("/goals", response_model=AccountGoals)
def goals(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """Body metrics, goal, daily target, training plan and the weight trend."""
    return account.goals(db, current_user)


@router.put("/goals", response_model=AccountGoals)
def update_goals(request: GoalsUpdate, db: Session = Depends(get_db_connection),
                 current_user: dict = Depends(get_current_user)):
    return account.update_goals(request, db, current_user)


@router.get("/dietary-needs", response_model=DietaryNeedsRead)
def dietary_needs(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """Allergies, diet and medical conditions. Free for everyone."""
    return account.dietary_needs(db, current_user)


@router.put("/dietary-needs", response_model=DietaryNeedsRead)
def update_dietary_needs(
    request: DietaryNeedsUpdate,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Replace the lists sent and leave the others; an empty list clears one."""
    return account.update_dietary_needs(request, db, current_user)


@router.get("/blends", response_model=AccountBlends)
def blends(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """Streak, intake, the next delivery and order history."""
    return account.blends(db, current_user)


@router.get("/meals", response_model=AccountMeals)
def meals(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """The week from the plan the caller follows, in their own portions."""
    return account.meals(db, current_user)


@router.get("/pantry", response_model=AccountPantry)
def pantry(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """The stock the caller cooks from, soonest to expire first."""
    return account.pantry(db, current_user)


@router.get("/ai", response_model=AccountAi)
def ai(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    """The assistant's models, what the caller may ask of it, and their usage."""
    return account.ai(db, current_user)
