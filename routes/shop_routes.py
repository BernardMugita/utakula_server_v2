"""The website shop's API.

The catalogue is public. Everything else needs an app login: kits are sized to
the person buying them. Checkout is rate limited on top of the one-prompt-at-a-
time rule, because each call puts a PIN prompt on a phone.
"""

from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.blend_order_controller import ordering_open
from controllers.shop_controller import ShopController
from schemas.shop_schema import BasketRead, CheckoutRequest, QuoteRequest, QuoteResponse, ShopBlend, ShopMe
from utils.auth_dependency import get_current_user
from utils.rate_limit import RateLimit

router = APIRouter(prefix="/shop", tags=["Shop"])
shop = ShopController()

checkout_limit = RateLimit("shop:checkout", max_requests=5, window_seconds=600)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/status")
def status():
    """Whether customers can order kits yet (BLEND_ORDERS_ENABLED)."""
    return {"ordering_open": ordering_open(None)}


@router.get("/blends", response_model=List[ShopBlend])
def list_blends(db: Session = Depends(get_db_connection)):
    """Blends on sale, at their standard dose."""
    return shop.blends(db)


@router.get("/me", response_model=ShopMe)
def me(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    return shop.me(db, current_user)


@router.post("/quote", response_model=QuoteResponse)
def quote(request: QuoteRequest, db: Session = Depends(get_db_connection),
          current_user: dict = Depends(get_current_user)):
    """The cart priced and sized for this customer. Read-only."""
    return shop.quote(db, request, current_user)


@router.post("/checkout", response_model=BasketRead, dependencies=[Depends(checkout_limit)])
async def checkout(request: CheckoutRequest, db: Session = Depends(get_db_connection),
                   current_user: dict = Depends(get_current_user)):
    """One kit order per item, one M-PESA prompt for the total."""
    return await shop.checkout(db, request, current_user)


@router.get("/baskets/{basket_id}", response_model=BasketRead)
async def basket(basket_id: str, db: Session = Depends(get_db_connection),
                 current_user: dict = Depends(get_current_user)):
    """Poll after checkout until the payment settles."""
    return await shop.basket(db, basket_id, current_user)


@router.get("/orders")
def orders(db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)):
    return shop.history(db, current_user)
