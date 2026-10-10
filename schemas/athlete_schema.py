from datetime import datetime, time
from typing import Annotated, Any, Dict, List, Optional

from pydantic import BaseModel, BeforeValidator, Field

from utils.enums import (
    BlendSlot,
    BodyGoal,
    DietaryRestriction,
    FoodAllergy,
    MedicalDietaryCondition,
    SessionDuration,
    TrainingDay,
    TrainingFocus,
)


def _body_goal_name(value: Any) -> str:
    """Accept any spelling of a body goal and store the canonical name.

    `BodyGoal` is the one enum whose value ("Muscle Gain") is not the form the
    app sends: the client, the meal plan controller and every test all use the
    enum *name* ("MUSCLE_GAIN"). Typing the field as the enum made Pydantic
    validate against the values, so a correct request was rejected with a 422
    before anything had a chance to normalise it.

    Unlike the lenient normaliser used at serve time, an unrecognised goal is
    refused here — this is the edge where a typo should be reported, not
    quietly turned into Maintenance.
    """
    if isinstance(value, BodyGoal):
        return value.name

    folded = str(value).strip().replace(" ", "_").upper()
    for member in BodyGoal:
        if folded in (member.name, member.value.replace(" ", "_").upper()):
            return member.name

    raise ValueError(
        f"Unknown body goal {value!r}. Expected one of: "
        + ", ".join(member.name for member in BodyGoal)
    )


# The canonical name, whatever spelling arrived.
BodyGoalName = Annotated[str, BeforeValidator(_body_goal_name)]


# --- Profile Schemas ---
class AthleteProfileSaveRequest(BaseModel):
    training_focus: TrainingFocus
    sessions_per_week: int = Field(default=3, ge=1, le=14)
    typical_session_minutes: int = Field(default=60, ge=15, le=300)
    preferred_slots: List[BlendSlot] = Field(default=[BlendSlot.PRE, BlendSlot.POST])
    # Health inputs. Enum-typed so an unknown allergen is rejected at the edge
    # rather than quietly failing to match anything downstream.
    body_goal: BodyGoalName = BodyGoal.MAINTENANCE.name
    allergies: List[FoodAllergy] = Field(default_factory=list)
    medical_conditions: List[MedicalDietaryCondition] = Field(default_factory=list)
    dietary_restrictions: List[DietaryRestriction] = Field(default_factory=list)
    # When training usually starts, Nairobi time ("18:30"). Blend reminders
    # are timed off it; leave unset for none.
    training_time: Optional[time] = None
    # Days the athlete trains. Empty: reminders run any day until the week's
    # target is met.
    training_days: List[TrainingDay] = Field(default_factory=list)
    blend_reminders_enabled: bool = True
    is_active: bool = True


class AthleteProfilePayload(BaseModel):
    id: str
    training_focus: str
    sessions_per_week: int
    typical_session_minutes: int
    preferred_slots: List[str]
    body_goal: str
    allergies: List[str]
    medical_conditions: List[str]
    dietary_restrictions: List[str]
    training_time: Optional[str] = None
    training_days: List[str] = []
    blend_reminders_enabled: bool = True
    is_active: bool


class AthleteProfileResponse(BaseModel):
    status: str
    message: str
    payload: Optional[AthleteProfilePayload] = None


# --- Prescribe Schemas ---
class PrescribeBlendRequest(BaseModel):
    slot: BlendSlot
    # Overrides the profile's typical session length for a one-off. Left unset,
    # the profile decides.
    session_duration: Optional[SessionDuration] = None


class ScaledIngredientItem(BaseModel):
    name: str
    grams_scaled: float
    optional: bool = False
    in_pantry: bool = False
    substituted: bool = False
    perishable: bool = False


class PrescribeBlendPayload(BaseModel):
    blend_food_id: str
    blend_name: str
    swahili_translation: str
    description: str
    slot: str
    scale: float
    total_kcal: float
    macros: Dict[str, Any]
    ingredients: List[ScaledIngredientItem]
    warnings: List[str] = []
    kit_price: Optional[float] = None


class PrescribeBlendResponse(BaseModel):
    status: str
    message: str
    payload: Optional[PrescribeBlendPayload] = None


# --- Catalogue Schemas ---
class CatalogueBlendItem(BaseModel):
    food_id: str
    name: str
    swahili_translation: str
    description: str
    image_url: Optional[str] = None
    reference_portion_grams: int
    total_kcal: float
    macros: Dict[str, Any]
    allergens: List[str] = []
    suitable_for_conditions: List[str] = []
    # True when this athlete's restrictions change the recipe. The listed
    # calories are the recipe as authored; prescribing re-totals the swap.
    requires_substitution: bool = False
    # KES for one delivered kit. Null: listed, but not on sale.
    kit_price: Optional[float] = None


class BlendCatalogueResponse(BaseModel):
    status: str
    message: str
    payload: List[CatalogueBlendItem] = []


# --- Log Schemas ---
class BlendLogAddRequest(BaseModel):
    """What was drunk, not how much of it.

    The serving is re-derived server side from the same inputs that produced
    the prescription, so a client cannot log a 300 kcal blend as 30 and walk
    off with the calorie budget.
    """

    blend_food_id: str
    slot: BlendSlot
    session_duration: Optional[SessionDuration] = None


class BlendLogItem(BaseModel):
    id: str
    blend_name: str
    slot: str
    scale: float
    consumed_at: datetime
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    fiber_g: float


class BlendLogListResponse(BaseModel):
    status: str
    message: str
    payload: List[BlendLogItem] = []


# --- Admin CRUD Schemas ---
class AdminIngredientEdgeSpec(BaseModel):
    ingredient_name: str
    grams: float = Field(gt=0)
    optional: bool = False


class AdminCreateBlendRequest(BaseModel):
    name: str
    swahili_translation: str = ""
    description: str = ""
    image_url: str = "blend-default.png"
    suitable_for_conditions: List[MedicalDietaryCondition] = Field(default_factory=list)
    ingredients: List[AdminIngredientEdgeSpec] = Field(min_length=1)
    # Leave unset to list the blend without selling kits of it yet.
    kit_price: Optional[int] = Field(default=None, ge=1)


class AdminDeleteBlendRequest(BaseModel):
    blend_food_id: str


# --- Streak ---
class BlendStreakPayload(BaseModel):
    # Weeks in a row the target was met; this week counts once it is.
    weeks: int
    # Blend days a week needed: the profile's sessions_per_week, at most 7.
    target: int
    days_this_week: int
    remaining: int
    days_left: int
    met_this_week: bool
    at_risk: bool


class BlendStreakResponse(BaseModel):
    status: str
    message: str
    payload: Optional[BlendStreakPayload] = None
