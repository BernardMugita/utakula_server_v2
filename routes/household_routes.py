from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.helpers.feature_access import Feature
from controllers.household_controller import HouseholdController
from controllers.new_meal_plan_controller import MealPlanController
from schemas.household_schema import (
    FamilyPlanResponse,
    FamilyWeekResponse,
    SwapOptionsResponse,
    SwapRequest,
    SwapTarget,
    HouseholdResponse,
    HouseholdSave,
    MemberAdd,
    MemberRef,
    MemberUpdate,
)
from utils.auth_dependency import require_feature

router = APIRouter(prefix="/households", tags=["Family meal plans"])
household_controller = HouseholdController()

# Family plans are Elite. A lapsed owner can still see their household; changing
# it and generating from it need a live subscription. The plan they saved stays
# theirs to edit either way — meal planning is free.
_read = require_feature(Feature.FAMILY_MEAL_PLAN, write=False)
_write = require_feature(Feature.FAMILY_MEAL_PLAN)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/get", response_model=HouseholdResponse)
async def get_household(db: Session = Depends(get_db_connection), current_user: dict = Depends(_read)):
    """The caller's household, with everyone's daily target. Null before it exists."""
    return household_controller.get(db, current_user)


@router.post("/save", response_model=HouseholdResponse)
async def save_household(
    request: HouseholdSave = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Create the household, with the caller in it, or rename it."""
    return household_controller.save(db, request, current_user)


@router.post("/members/add", response_model=HouseholdResponse)
async def add_member(
    request: MemberAdd = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    return household_controller.add_member(db, request, current_user)


@router.post("/members/update", response_model=HouseholdResponse)
async def update_member(
    request: MemberUpdate = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    return household_controller.update_member(db, request, current_user)


@router.post("/members/remove", response_model=HouseholdResponse)
async def remove_member(
    request: MemberRef = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    return household_controller.remove_member(db, request, current_user)


@router.post("/suggest_plan", response_model=FamilyPlanResponse)
async def suggest_family_plan(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """A week for the whole household. Save it with /meal_plans/add_new_plan or
    /meal_plans/update_meal_plan, passing household_id and family_reference_kcal."""
    return await household_controller.suggest_plan(db, current_user, MealPlanController.plannable_foods)


@router.post("/swap_options", response_model=SwapOptionsResponse)
async def swap_options(
    request: SwapTarget = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_read),
):
    """What one person could have instead of one dish: safe for them, same part of the meal."""
    return household_controller.swap_options(db, request, current_user, MealPlanController.plannable_foods)


@router.post("/swap", response_model=FamilyWeekResponse)
async def swap(
    request: SwapRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_write),
):
    """Give one person something else at one sitting; swap_food_id null puts them back."""
    return household_controller.swap(db, request, current_user, MealPlanController.plannable_foods)
