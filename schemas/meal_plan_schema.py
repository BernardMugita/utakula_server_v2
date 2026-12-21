# schemas/meal_plan_schema.py
from enum import Enum
from typing import Dict, Literal, Optional, Union
import uuid
from pydantic import BaseModel, Field


class MacroBreakdown(BaseModel):
    """Macro nutrient breakdown for a food portion"""
    protein_g: float
    carbs_g: float
    fat_g: float
    fiber_g: float


class PortionSwap(BaseModel):
    """What this person eats instead, at the same energy as their share."""
    food_id: str
    name: str
    image_url: Optional[str] = None
    grams: float


class MemberPortion(BaseModel):
    """One person's share of a food in a family plan."""
    member_id: str
    name: str
    grams: float
    calories: float
    swap: Optional[PortionSwap] = None


class SelectedFood(BaseModel):
    """Food item as returned by _hydrate_meal_plan"""
    id: str
    name: str
    image_url: str
    grams: float
    servings: float
    calories_per_100g: float
    total_calories: float
    macros: Optional[MacroBreakdown] = None
    # Family plans only. Worked out by the server; anything sent is replaced.
    member_portions: Optional[list[MemberPortion]] = None


class Member(BaseModel):
    id: str


class MealPlan(BaseModel):
    """Single meal plan containing breakfast, lunch, and supper"""
    breakfast: list[SelectedFood] | list
    lunch: list[SelectedFood] | list
    supper: list[SelectedFood] | list


class DayMealPlan(BaseModel):
    """Meal plan for a single day"""
    day: str
    meal_plan: MealPlan
    total_calories: float
    total_macros: Optional[MacroBreakdown] = None


# ── Input schemas (what the app sends up) ────────────────────────────────────

class MealPlanCreate(BaseModel):
    """Schema for creating a new meal plan"""
    meal_plan: list[DayMealPlan]
    # A family plan: the caller's household, and the target the grams were
    # built for (from /households/suggest_plan).
    household_id: Optional[str] = None
    family_reference_kcal: Optional[float] = Field(default=None, ge=600, le=6000)


class MealPlanUpdate(BaseModel):
    """Schema for updating an existing meal plan"""
    meal_plan: list[DayMealPlan]
    # Absent, or the caller's own plan: their plan. Someone else's: a plan
    # shared with the caller, which they may change only as an editor.
    meal_plan_id: Optional[str] = None
    # Turning the plan into the household's family plan, as on create.
    household_id: Optional[str] = None
    family_reference_kcal: Optional[float] = Field(default=None, ge=600, le=6000)
    # "PERSONAL" turns a family plan back into one person's.
    plan_type: Optional[str] = None


class PlanSource(str, Enum):
    """Which generator builds the plan."""

    LIBRARY = "LIBRARY"
    PANTRY = "PANTRY"


class ShoppingListEntry(BaseModel):
    """One line of what to buy to finish a partially covered week."""

    role: str
    needed_grams: float
    meals_affected: int
    meals: list[str] = []
    suggestions: list[str] = []


DayName = Literal["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


class MealPlanPreferences(BaseModel):
    """Schema for meal plan preferences with optional TDEE override"""
    body_goal: str = Field(..., description="User's body goal: WEIGHT_LOSS, MUSCLE_GAIN, or MAINTENANCE")
    dietary_restrictions: Optional[list[str]] = Field(default=[], description="List of dietary restrictions")
    allergies: Optional[list[str]] = Field(default=[], description="List of food allergies")
    medical_conditions: Optional[list[str]] = Field(default=[], description="List of medical conditions")
    daily_calorie_target: Optional[int] = Field(None, description="Optional manual calorie target override.")
    use_calculated_tdee: bool = Field(default=True, description="If True, uses TDEE from user metrics.")
    # Defaults to LIBRARY so existing clients keep the behaviour they have.
    mode: PlanSource = Field(
        default=PlanSource.LIBRARY,
        description="LIBRARY builds from the whole food library; PANTRY builds from home stock.",
    )
    days: Optional[list[DayName]] = Field(
        default=None,
        min_length=1,
        max_length=7,
        description="Plan only these days, in this order. A whole week if absent.",
    )


# ── Read schemas (what the API sends back) ───────────────────────────────────

class MealPlanRead(BaseModel):
    """Schema for reading a meal plan — matches _hydrate_meal_plan output"""
    id: str
    user_id: str
    members: list
    meal_plan: list[DayMealPlan]
    plan_type: str = "PERSONAL"
    household_id: Optional[str] = None
    family_reference_kcal: Optional[float] = None

    class Config:
        from_attributes = True


class SharedMealPlanRead(BaseModel):
    """Schema for reading a shared meal plan"""
    id: str
    user_id: str
    owner: str
    members: list
    meal_plan: list[DayMealPlan]

    class Config:
        from_attributes = True


class SuggestedMealPlan(BaseModel):
    """Schema for a suggested meal plan (not yet saved)"""
    id: str
    members: list
    meal_plan: list[DayMealPlan] | list | str
    calculated_tdee: Optional[float] = None
    target_calories: Optional[float] = None

    # Only meaningful for PANTRY mode. Library mode always covers the week, so
    # these stay at their defaults rather than being absent — one response shape
    # for both modes keeps the client from branching on presence.
    source: PlanSource = PlanSource.LIBRARY
    days_covered: int = 7
    meals_covered: int = 21
    meals_total: int = 21
    fully_covered: bool = True
    coverage_message: Optional[str] = None
    shopping_list: list[ShoppingListEntry] = []


class FoodFeedbackRequest(BaseModel):
    """An explicit judgement about a suggested food."""

    food_id: str
    signal: str = Field(
        default="disliked",
        description="disliked | removed | swapped | kept",
    )


class FoodFeedbackResponse(BaseModel):
    status: str
    message: str


class MealPlanGet(BaseModel):
    """Schema for getting a meal plan by ID"""
    id: uuid.UUID


# ── Response schemas ──────────────────────────────────────────────────────────

class CreateMealPlanResponse(BaseModel):
    status: str
    message: str
    payload: MealPlanRead | str | list


class SuggestMealPlanResponse(BaseModel):
    status: str
    message: str
    payload: SuggestedMealPlan | str | list


class RetrieveMealPlanResponse(BaseModel):
    status: str
    message: str
    payload: MealPlanRead | list[MealPlanRead] | str


class UpdateMealPlanResponse(BaseModel):
    status: str
    message: str
    payload: MealPlanRead | str


class FetchMemberPlansResponse(BaseModel):
    status: str
    message: str
    payload: list[SharedMealPlanRead] | str

    class Config:
        from_attributes = True