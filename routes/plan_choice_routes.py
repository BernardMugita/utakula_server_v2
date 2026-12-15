from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.plan_choice_controller import PlanChoiceController
from schemas.plan_choice_schema import PlanChoiceRequest, PlanChoiceResponse
from utils.auth_dependency import get_current_user

router = APIRouter(prefix="/meal_plans/choice", tags=["Meal plan choice"])
choice_controller = PlanChoiceController()


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/get", response_model=PlanChoiceResponse)
async def get_choice(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Which plan is active, and which one reminders read."""
    return choice_controller.get_choice(db, current_user)


@router.post("/set_active", response_model=PlanChoiceResponse)
async def set_active(
    request: PlanChoiceRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Show a shared plan on the dashboard, or null to go back to one's own."""
    return choice_controller.set_active(db, request, current_user)


@router.post("/set_reminder", response_model=PlanChoiceResponse)
async def set_reminder(
    request: PlanChoiceRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Point meal reminders at a plan, or null to follow the active one."""
    return choice_controller.set_reminder(db, request, current_user)
