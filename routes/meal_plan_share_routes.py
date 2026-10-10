from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.helpers.feature_access import Feature
from controllers.meal_plan_share_controller import MealPlanShareController
from schemas.meal_plan_share_schema import ShareInviteRequest, ShareInviteResponse
from utils.auth_dependency import require_feature

router = APIRouter(prefix="/meal_plans/shares", tags=["Meal plan sharing"])
share_controller = MealPlanShareController()

# Sharing is the owner's paid feature. Members are never gated: answering an
# invite and reading a shared plan stay free.
_owner_write = require_feature(Feature.SHARED_MEAL_PLAN)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/invite", response_model=ShareInviteResponse)
async def invite(
    request: ShareInviteRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_write),
):
    """Invite people by email to the caller's own meal plan."""
    return share_controller.invite(db, request, current_user)
