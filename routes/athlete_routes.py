from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.athlete_controller import AthleteController
from schemas.athlete_schema import (
    AdminCreateBlendRequest,
    AdminDeleteBlendRequest,
    AthleteProfileResponse,
    AthleteProfileSaveRequest,
    BlendCatalogueResponse,
    BlendLogAddRequest,
    BlendLogListResponse,
    PrescribeBlendRequest,
    PrescribeBlendResponse,
)
from controllers.helpers.feature_access import Feature
from utils.auth_dependency import require_admin, require_feature

router = APIRouter(prefix="/athlete", tags=["Athlete-0"])
athlete_controller = AthleteController()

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
