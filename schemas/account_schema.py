"""Shapes served by /account/*: the signed-in user's own dashboard on the web."""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from utils.enums import DietaryRestriction, FoodAllergy, MedicalDietaryCondition

ActivityLevel = Literal[
    "sedentary", "lightly_active", "moderately_active", "very_active", "extra_active"
]
BodyGoalName = Literal["WEIGHT_LOSS", "MUSCLE_GAIN", "MAINTENANCE"]


# ── Subscription ──

class FeatureAccess(BaseModel):
    key: str
    name: str
    access: Literal["full", "read_only", "none"]
    required_tier: str


class PlanOption(BaseModel):
    membership_id: str
    name: str
    tier: str
    price: float
    billing_cycle: str
    description: Optional[str] = None


class PaymentLine(BaseModel):
    payment_id: str
    description: str
    kind: Literal["subscription", "blends"]
    amount: float
    currency: str
    status: str
    receipt: Optional[str] = None
    failure_reason: Optional[str] = None
    created_at: datetime
    paid_at: Optional[datetime] = None


class AccountSubscription(BaseModel):
    tier: str
    status: Optional[str] = None
    is_active: bool
    plan_name: Optional[str] = None
    membership_id: Optional[str] = None
    price: Optional[float] = None
    billing_cycle: Optional[str] = None
    currency: str = "KES"
    started_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    days_remaining: Optional[int] = None
    auto_renew: bool = False
    cancelled_at: Optional[datetime] = None
    trial_ends_at: Optional[datetime] = None
    grace_ends_at: Optional[datetime] = None
    trial_available: bool = True
    can_cancel: bool = False
    message: str
    features: List[FeatureAccess]
    plans: List[PlanOption]
    payments: List[PaymentLine]


class CancelRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


class RenewRequest(BaseModel):
    membership_id: str
    phone_number: str = Field(..., min_length=9, max_length=20)


class PaymentProgress(BaseModel):
    payment_id: str
    payment_status: str
    message: str
    receipt: Optional[str] = None
    failure_reason: Optional[str] = None
    ends_at: Optional[datetime] = None


# ── Goals ──

class BodyMetrics(BaseModel):
    weight_kg: float
    height_cm: float
    body_fat_percentage: float
    activity_level: str
    age: int
    gender: str
    tdee: Optional[float] = None
    updated_at: datetime


class WeightPoint(BaseModel):
    date: date
    weight_kg: float


class Training(BaseModel):
    focus: str
    sessions_per_week: int
    session_minutes: Optional[int] = None
    training_days: List[str] = []
    training_time: Optional[str] = None


class AccountGoals(BaseModel):
    metrics: Optional[BodyMetrics] = None
    body_goal: Optional[str] = None
    # The goal is kept on the Athlete-0 profile; without one it is chosen per
    # plan in the app and cannot be saved here.
    can_set_goal: bool
    daily_target: Optional[int] = None
    training: Optional[Training] = None
    weight_history: List[WeightPoint]


class GoalsUpdate(BaseModel):
    weight_kg: Optional[float] = Field(None, ge=25, le=350)
    body_fat_percentage: Optional[float] = Field(None, ge=3, le=60)
    activity_level: Optional[ActivityLevel] = None
    body_goal: Optional[BodyGoalName] = None


# ── Dietary needs ──

class DietaryNeedsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    allergies: List[str]
    dietary_restrictions: List[str]
    medical_conditions: List[str]


class DietaryNeedsUpdate(BaseModel):
    """Each list sent replaces the saved one; one left out is not touched."""

    allergies: Optional[List[FoodAllergy]] = None
    dietary_restrictions: Optional[List[DietaryRestriction]] = None
    medical_conditions: Optional[List[MedicalDietaryCondition]] = None


# ── Blends ──

class Streak(BaseModel):
    weeks: int
    target: int
    days_this_week: int
    remaining: int
    days_left: int
    met_this_week: bool
    at_risk: bool


class Intake(BaseModel):
    kits: int
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float


class WeekCount(BaseModel):
    week_start: date
    kits: int


class LogLine(BaseModel):
    blend_name: str
    slot: str
    consumed_at: datetime
    kcal: float
    protein_g: float


class AccountBlends(BaseModel):
    has_athlete_profile: bool
    streak: Optional[Streak] = None
    last_30_days: Intake
    weeks: List[WeekCount]
    recent_logs: List[LogLine]
    next_delivery: Optional[Dict[str, Any]] = None
    orders: List[Dict[str, Any]]


# ── Meals ──

class MealFood(BaseModel):
    food_id: Optional[str] = None
    name: str
    grams: float
    kcal: float
    image_url: Optional[str] = None
    # Set when, on a family plan, this person eats something else here.
    instead_of: Optional[str] = None


class MealDay(BaseModel):
    day: str
    is_today: bool
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    meals: Dict[str, List[MealFood]]


class AccountMeals(BaseModel):
    has_plan: bool
    plan_id: Optional[str] = None
    plan_type: Optional[str] = None
    # Whose plan it is, when it is someone else's.
    shared_from: Optional[str] = None
    paused: bool = False
    today: str
    daily_target: Optional[int] = None
    days: List[MealDay] = []


# ── Pantry ──

class PantryLine(BaseModel):
    food_name: str
    image_url: Optional[str] = None
    quantity_grams: float
    unit: str
    expires_at: Optional[datetime] = None
    days_left: Optional[int] = None


class AccountPantry(BaseModel):
    access: Literal["full", "read_only", "none"]
    required_tier: str
    shared_from: Optional[str] = None
    expired: int = 0
    expiring_soon: int = 0
    total: int = 0
    items: List[PantryLine] = []


# ── AI assistant ──

class AiModel(BaseModel):
    id: str
    name: str
    provider: str
    role: str


class AiCapability(BaseModel):
    key: str
    name: str
    access: Literal["full", "read_only", "none"]
    required_tier: Optional[str] = None


class AiPeriod(BaseModel):
    turns: int = 0
    requests: int = 0
    recipes: int = 0
    tokens: int = 0
    actions: int = 0
    failed: int = 0


class AiDay(BaseModel):
    date: date
    turns: int


class AccountAi(BaseModel):
    models: List[AiModel]
    capabilities: List[AiCapability]
    this_month: AiPeriod
    last_month: AiPeriod
    all_time: AiPeriod
    first_used_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    days: List[AiDay]
