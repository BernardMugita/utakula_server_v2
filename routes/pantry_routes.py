from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.pantry_controller import PantryController
from schemas.pantry_schema import (
    PantryAddRequest,
    PantryItemRemove,
    PantryResponse,
    PantrySeedRequest,
)
from controllers.helpers.feature_access import Feature
from utils.auth_dependency import require_feature

router = APIRouter(prefix="/pantry", tags=["Pantry"])
pantry_controller = PantryController()

# The pantry is a paid feature. A lapsed subscriber keeps the reads, so they can
# still see what they built, but loses every write.
_read = require_feature(Feature.PANTRY, write=False)
_write = require_feature(Feature.PANTRY)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/list", response_model=PantryResponse)
async def list_pantry(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """Everything the user currently has at home."""
    return pantry_controller.get_pantry(db, current_user)


@router.post("/add", response_model=PantryResponse)
async def add_pantry_items(
    request: PantryAddRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Add or correct stock. Set `replace` to overwrite rather than top up."""
    return pantry_controller.add_items(db, request, current_user)


@router.post("/remove", response_model=PantryResponse)
async def remove_pantry_item(
    request: PantryItemRemove = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Take a food out of the user's stock entirely."""
    return pantry_controller.remove_item(db, request, current_user)


@router.post("/seed_from_history", response_model=PantryResponse)
async def seed_pantry(
    request: PantrySeedRequest = Body(default=PantrySeedRequest()),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Prefill an empty pantry from the foods this user's saved plans use."""
    return pantry_controller.seed_from_history(db, request, current_user)
