from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.athlete_controller import AthleteController
from controllers.blend_order_controller import BlendOrderController
from schemas.athlete_schema import (
    AdminCreateBlendRequest,
    AdminDeleteBlendRequest,
    AthleteProfileResponse,
    AthleteProfileSaveRequest,
    BlendCatalogueResponse,
    BlendLogAddRequest,
    BlendLogListResponse,
    BlendStreakResponse,
    PrescribeBlendRequest,
    PrescribeBlendResponse,
)
from schemas.blend_order_schema import (
    AdminBlendOrderStatusRequest,
    AdminHolidayRequest,
    AdminRemoveHolidayRequest,
    AdminSetKitPriceRequest,
    BlendOrderCheckoutRequest,
    BlendOrderGet,
    BlendOrderListResponse,
    BlendOrderQuoteRequest,
    BlendOrderQuoteResponse,
    BlendOrderResponse,
)
from controllers.helpers.feature_access import Feature
from utils.auth_dependency import require_admin, require_feature

router = APIRouter(prefix="/athlete", tags=["Athlete-0"])
athlete_controller = AthleteController()
blend_order_controller = BlendOrderController()

# Athlete-0 is a paid feature. A lapsed subscriber keeps the reads, so they can
# still see what they built, but loses every write.
_read = require_feature(Feature.ATHLETE_ZERO, write=False)
_write = require_feature(Feature.ATHLETE_ZERO)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/profile/get", response_model=AthleteProfileResponse)
async def get_profile(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """Retrieve current user's Athlete-0 profile."""
    return athlete_controller.get_profile(db, current_user)


@router.post("/profile/save", response_model=AthleteProfileResponse)
async def save_profile(
    request: AthleteProfileSaveRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Create or update Athlete-0 training focus and session preferences."""
    return athlete_controller.save_profile(db, request, current_user)


@router.post("/blends/catalogue", response_model=BlendCatalogueResponse)
async def get_catalogue(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """List all Athlete-0 blends, filtered by user allergens."""
    return athlete_controller.get_catalogue(db, current_user)


@router.post("/blends/prescribe", response_model=PrescribeBlendResponse)
async def prescribe_blend(
    request: PrescribeBlendRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Prescribe and scale a blend based on slot, training focus, body goal, weight, and pantry status."""
    return athlete_controller.prescribe_blend(db, request, current_user)


@router.post("/log/add")
async def add_log(
    request: BlendLogAddRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Log a consumed blend and decrement pantry stock."""
    return athlete_controller.add_log(db, request, current_user)


@router.post("/log/list", response_model=BlendLogListResponse)
async def list_logs(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """List user's consumed blend logs."""
    return athlete_controller.list_logs(db, current_user)


@router.post("/streak/get", response_model=BlendStreakResponse)
async def get_streak(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """The caller's weekly blend streak and where this week stands."""
    return athlete_controller.get_streak(db, current_user)


@router.post("/admin/blends/create")
async def admin_create_blend(
    request: AdminCreateBlendRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: add a new blend food and its ingredient edges."""
    return athlete_controller.admin_create_blend(db, request, current_user)


@router.post("/admin/blends/delete")
async def admin_delete_blend(
    request: AdminDeleteBlendRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: delete a blend food and its ingredient edges."""
    return athlete_controller.admin_delete_blend(db, request, current_user)


# ── Ordering a blend kit ─────────────────────────────────────────────────────


@router.post("/orders/quote", response_model=BlendOrderQuoteResponse)
async def quote_blend_order(
    request: BlendOrderQuoteRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """What a kit of this blend would hold for the caller, what to buy fresh, and the price."""
    return blend_order_controller.quote(db, request, current_user)


@router.post("/orders/checkout", response_model=BlendOrderResponse)
async def checkout_blend_order(
    request: BlendOrderCheckoutRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Order a kit and pay with M-PESA. Poll /athlete/orders/get until paid or failed."""
    return await blend_order_controller.checkout(db, request, current_user)


@router.post("/orders/get", response_model=BlendOrderResponse)
async def get_blend_order(
    request: BlendOrderGet = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """One of the caller's orders. Checks with M-PESA if payment is late."""
    return await blend_order_controller.get_order(db, request, current_user)


@router.post("/orders/list", response_model=BlendOrderListResponse)
async def list_blend_orders(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """The caller's orders, newest first."""
    return blend_order_controller.list_orders(db, current_user)


@router.post("/admin/orders/queue", response_model=BlendOrderListResponse)
async def admin_order_queue(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: paid, undelivered orders in delivery-window order."""
    return blend_order_controller.admin_queue(db, current_user)


@router.post("/admin/orders/status", response_model=BlendOrderResponse)
async def admin_order_status(
    request: AdminBlendOrderStatusRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: mark an order dispatched, delivered or cancelled."""
    return blend_order_controller.admin_update_status(db, request, current_user)


@router.post("/admin/blends/price")
async def admin_set_kit_price(
    request: AdminSetKitPriceRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: set what a kit of a blend costs, or take it off sale."""
    return blend_order_controller.admin_set_price(db, request, current_user)


@router.post("/admin/holidays/list")
async def admin_list_holidays(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: no-delivery days for the next year, statutory and admin-entered."""
    return blend_order_controller.admin_list_holidays(db, current_user)


@router.post("/admin/holidays/add")
async def admin_add_holiday(
    request: AdminHolidayRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: close a day (an Idd, a gazetted holiday). Kits due that day move and customers are told."""
    return blend_order_controller.admin_add_holiday(db, request, current_user)


@router.post("/admin/holidays/remove")
async def admin_remove_holiday(
    request: AdminRemoveHolidayRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(require_admin),
):
    """Admin route: reopen an admin-entered holiday."""
    return blend_order_controller.admin_remove_holiday(db, request, current_user)
