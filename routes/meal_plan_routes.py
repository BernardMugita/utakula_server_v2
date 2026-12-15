from typing import List
from fastapi import APIRouter, Body, Depends, Header
from sqlalchemy.orm import Session
from connect import SessionLocal

# from controllers.meal_plan_controller import MealPlanController
from controllers.new_meal_plan_controller import MealPlanController
from utils.auth_dependency import get_current_user
from schemas.meal_plan_schema import MealPlanPreferences, CreateMealPlanResponse, FetchMemberPlansResponse, MealPlanCreate, MealPlanUpdate, RetrieveMealPlanResponse, SuggestMealPlanResponse, UpdateMealPlanResponse, FoodFeedbackRequest, FoodFeedbackResponse

router = APIRouter()
meal_plan_controller = MealPlanController()

# Dependency to get the SQLAlchemy session
def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        
@router.post("/meal_plans/add_new_plan", response_model=CreateMealPlanResponse)
async def create_food(
    meal_plan_data: MealPlanCreate = Body(...),
    db: Session = Depends(get_db_connection),
    authorization: str = Header(...)
):
    return meal_plan_controller.create_meal_plan(meal_plan_data, db, authorization)

@router.post("/meal_plans/suggest_plan", response_model=SuggestMealPlanResponse)
async def suggest_meal_plan(
    meal_plan_preferences: MealPlanPreferences = Body(...),
    db: Session = Depends(get_db_connection),
    authorization: str = Header(...)
):
    return await meal_plan_controller.suggest_meal_plan(meal_plan_preferences, db, authorization)


@router.post("/meal_plans/get_user_meal_plan", response_model=RetrieveMealPlanResponse) 
async def get_food(db: Session = Depends(get_db_connection), authorization: str = Header(...)):
    return meal_plan_controller.get_user_meal_plan(db, authorization)

@router.post("/meal_plans/update_meal_plan", response_model=UpdateMealPlanResponse)
async def update_meal_plan(
    db: Session = Depends(get_db_connection), 
    meal_plan_data: MealPlanUpdate = Body(...),
    authorization: str = Header(...)
):
    return meal_plan_controller.update_user_meal_plan(db, meal_plan_data, authorization)

@router.post("/meal_plans/fetch_plans", response_model=FetchMemberPlansResponse)
async def fetch_member_meal_plans(
    db: Session = Depends(get_db_connection),
    authorization: str = Header(...)
):
    return meal_plan_controller.get_member_meal_plans(db, authorization)

@router.post("/meal_plans/food_feedback", response_model=FoodFeedbackResponse)
async def submit_food_feedback(
    feedback: FoodFeedbackRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Tell us a suggested food was wrong, without waiting to be offered it again."""
    return meal_plan_controller.submit_food_feedback(db, feedback, current_user)
