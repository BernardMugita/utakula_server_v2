from typing import Optional

from pydantic import BaseModel, Field, field_validator

from schemas.meal_plan_schema import DayMealPlan

ACTIVITY_LEVELS = ("sedentary", "lightly_active", "moderately_active", "very_active", "extra_active")
BODY_GOALS = ("WEIGHT_LOSS", "MUSCLE_GAIN", "MAINTENANCE")


class HouseholdSave(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


class MemberDetails(BaseModel):
    """What the owner enters for a person. All optional on an update."""

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=50)
    age: Optional[int] = Field(default=None, ge=2, le=120)
    sex: Optional[str] = None
    weight_kg: Optional[float] = Field(default=None, gt=0, le=500)
    height_cm: Optional[float] = Field(default=None, gt=0, le=300)
    activity_level: Optional[str] = None
    body_goal: Optional[str] = None
    tdee: Optional[float] = Field(default=None, ge=600, le=6000)
    allergies: Optional[list[str]] = None
    dietary_restrictions: Optional[list[str]] = None
    medical_conditions: Optional[list[str]] = None

    @field_validator("sex")
    @classmethod
    def _sex(cls, value):
        if value is not None and value.lower() not in ("male", "female"):
            raise ValueError("sex must be 'male' or 'female'")
        return value.lower() if value else value

    @field_validator("activity_level")
    @classmethod
    def _activity(cls, value):
        if value is not None and value not in ACTIVITY_LEVELS:
            raise ValueError(f"activity_level must be one of: {', '.join(ACTIVITY_LEVELS)}")
        return value

    @field_validator("body_goal")
    @classmethod
    def _goal(cls, value):
        if value is not None and value not in BODY_GOALS:
            raise ValueError(f"body_goal must be one of: {', '.join(BODY_GOALS)}")
        return value


class MemberAdd(MemberDetails):
    display_name: str = Field(..., min_length=1, max_length=50)
    # Someone on the owner's plan, whose own profile supplies their target.
    linked_user_id: Optional[str] = None
    # Required for anyone without an account: the owner confirms they may
    # enter this person's details.
    consent: bool = False


class MemberUpdate(MemberDetails):
    member_id: str


class MemberRef(BaseModel):
    member_id: str


class HouseholdMemberRead(BaseModel):
    id: str
    display_name: str
    is_owner: bool
    has_account: bool
    # Left empty for another adult with an account: their profile is theirs.
    age: Optional[int] = None
    sex: Optional[str] = None
    weight_kg: Optional[float] = None
    height_cm: Optional[float] = None
    activity_level: Optional[str] = None
    body_goal: Optional[str] = None
    tdee: Optional[float] = None
    allergies: list[str] = []
    dietary_restrictions: list[str] = []
    medical_conditions: list[str] = []
    target_kcal: Optional[float] = None
    # entered | profile | formula | table
    target_source: Optional[str] = None
    # Why there is no target yet, in words for the owner.
    problem: Optional[str] = None


class HouseholdRead(BaseModel):
    id: str
    name: str
    members: list[HouseholdMemberRead]
    max_members: int
    # Whether the owner's saved plan is this household's family plan.
    has_family_plan: bool


class HouseholdResponse(BaseModel):
    status: str
    message: str
    payload: HouseholdRead | str | None


class FamilyMemberTarget(BaseModel):
    member_id: str
    name: str
    target_kcal: float
    source: str


class FamilyPlanSuggestion(BaseModel):
    household_id: str
    family_reference_kcal: float
    members: list[FamilyMemberTarget]
    meal_plan: list[DayMealPlan]


class FamilyPlanResponse(BaseModel):
    status: str
    message: str
    payload: FamilyPlanSuggestion | str | list


class SwapTarget(BaseModel):
    """One person's share of one dish at one sitting."""

    day: str = Field(..., max_length=12)
    meal: str = Field(..., pattern="^(breakfast|lunch|supper)$")
    food_id: str
    member_id: str


class SwapRequest(SwapTarget):
    """None puts them back on the shared dish."""

    swap_food_id: Optional[str] = None


class SwapOption(BaseModel):
    food_id: str
    name: str
    image_url: Optional[str] = None
    grams: float


class SwapOptionsResponse(BaseModel):
    status: str
    message: str
    payload: list[SwapOption] | str


class FamilyWeekResponse(BaseModel):
    status: str
    message: str
    payload: list[DayMealPlan] | str
