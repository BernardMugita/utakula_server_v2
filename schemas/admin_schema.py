"""Request and response shapes for the admin API (routes/admin_routes.py).

Kept apart from the app's schemas on purpose: the mobile endpoints wrap every
reply in {status, message, payload} and accept partial shapes the app has
always sent. The admin site is a new client, so it gets plain resources and
validation strict enough that a typo cannot reach the meal planner.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Dict, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, field_validator

from controllers.helpers.food_roles import FoodRole
from models.food_model import MealTypeEnum
from utils.enums import BlendOrderStatus, DietaryRestriction, FoodAllergy, MedicalDietaryCondition

MACRO_NUTRIENTS = ("Carbohydrate", "Protein", "Fat", "Fiber")
BLEND_ROLE = "blend"
FOOD_ROLES = tuple(role.value for role in FoodRole) + (BLEND_ROLE,)
NUTRIENTS = ("carbohydrate", "protein", "fat", "fiber")


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


# The database keeps UTC without saying so. Sent as is, a browser would read it
# as local time, three hours out in Nairobi.
UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


# ── Foods ────────────────────────────────────────────────────────────────────

class Nutrient(BaseModel):
    amount: float = Field(ge=0)
    calories: float = Field(ge=0)
    unit: str = "g"


class Calories(BaseModel):
    total: int = Field(ge=0)
    breakdown: Dict[str, Nutrient] = {}

    @field_validator("breakdown")
    @classmethod
    def known_nutrients(cls, value: Dict[str, Nutrient]) -> Dict[str, Nutrient]:
        unknown = set(value) - set(NUTRIENTS)
        if unknown:
            raise ValueError(f"Unknown nutrients: {', '.join(sorted(unknown))}")
        return value


def _check_members(values: Optional[List[str]], allowed, label: str) -> Optional[List[str]]:
    if values is None:
        return values
    valid = {item.value for item in allowed}
    bad = [v for v in values if v not in valid]
    if bad:
        raise ValueError(f"Unknown {label}: {', '.join(bad)}")
    # Order-preserving de-duplication.
    return list(dict.fromkeys(values))


class FoodFields(BaseModel):
    """Every editable column of a food. All optional so PATCH can reuse it."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=50)
    swahili_name: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=255)
    image_url: Optional[str] = Field(default=None, max_length=100)
    macro_nutrient: Optional[str] = None
    meal_type: Optional[str] = None
    role: Optional[str] = None
    reference_portion_grams: Optional[int] = Field(default=None, gt=0, le=5000)
    is_plannable: Optional[bool] = None
    is_perishable: Optional[bool] = None
    sealed_separately: Optional[bool] = None
    allergens: Optional[List[str]] = None
    dietary_tags: Optional[List[str]] = None
    suitable_for_conditions: Optional[List[str]] = None
    calories: Optional[Calories] = None

    @field_validator("name", "swahili_name", "description", "image_url")
    @classmethod
    def strip(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() if isinstance(value, str) else value

    @field_validator("macro_nutrient")
    @classmethod
    def known_macro(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in MACRO_NUTRIENTS:
            raise ValueError(f"macro_nutrient must be one of {', '.join(MACRO_NUTRIENTS)}")
        return value

    @field_validator("meal_type")
    @classmethod
    def known_meal_type(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in {m.value for m in MealTypeEnum}:
            raise ValueError("Unknown meal_type")
        return value

    @field_validator("role")
    @classmethod
    def known_role(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in FOOD_ROLES:
            raise ValueError(f"role must be one of {', '.join(FOOD_ROLES)}")
        return value

    @field_validator("allergens")
    @classmethod
    def known_allergens(cls, value):
        return _check_members(value, FoodAllergy, "allergens")

    @field_validator("dietary_tags")
    @classmethod
    def known_tags(cls, value):
        return _check_members(value, DietaryRestriction, "dietary tags")

    @field_validator("suitable_for_conditions")
    @classmethod
    def known_conditions(cls, value):
        return _check_members(value, MedicalDietaryCondition, "conditions")


class FoodCreateRequest(FoodFields):
    name: str = Field(min_length=1, max_length=50)
    macro_nutrient: str
    meal_type: str
    calories: Calories


class FoodUpdateRequest(FoodFields):
    """Only the fields sent are changed; send null to clear a nullable one."""


class IngredientLine(BaseModel):
    ingredient_id: str
    grams_per_reference: float = Field(gt=0, le=5000)
    optional: bool = False


class IngredientsRequest(BaseModel):
    ingredients: List[IngredientLine]


class IngredientRead(IngredientLine):
    name: str


class FeedbackCounts(BaseModel):
    kept: int = 0
    removed: int = 0
    swapped: int = 0
    disliked: int = 0


class AdminFood(BaseModel):
    id: str
    name: str
    swahili_name: Optional[str]
    description: Optional[str]
    image_url: Optional[str]
    macro_nutrient: str
    meal_type: str
    role: Optional[str]
    reference_portion_grams: int
    is_plannable: bool
    is_perishable: bool
    sealed_separately: bool
    kit_price: Optional[Decimal]
    allergens: List[str]
    dietary_tags: List[str]
    suitable_for_conditions: List[str]
    calories: Optional[Calories]
    ingredient_count: int
    times_planned: int
    feedback: FeedbackCounts


class AdminFoodDetail(AdminFood):
    ingredients: List[IngredientRead]
    used_in: List[Dict[str, str]]


class FoodOptions(BaseModel):
    macro_nutrients: List[str]
    meal_types: List[str]
    roles: List[str]
    allergens: List[str]
    dietary_tags: List[str]
    conditions: List[str]
    nutrients: List[str]


# ── Users ────────────────────────────────────────────────────────────────────

class AdminUserRow(BaseModel):
    id: str
    username: str
    email: str
    role: str
    login_type: str
    has_device: bool
    has_meal_plan: bool
    has_metrics: bool
    is_athlete: bool
    subscription_status: Optional[str]
    membership_name: Optional[str]
    # Null where not known: accounts older than the columns, or not seen since.
    created_at: Optional[UtcDatetime]
    updated_at: Optional[UtcDatetime]
    last_login_at: Optional[UtcDatetime]
    last_active_at: Optional[UtcDatetime]
    suspended_at: Optional[UtcDatetime]
    suspended_reason: Optional[str]


class AdminUserDetail(AdminUserRow):
    """Body metrics and body goals are private to the user: never add them here."""
    subscription: Optional[dict]
    payments: List[dict]
    meal_plan: Optional[dict]
    athlete: Optional[dict]
    household: Optional[dict]
    feedback: FeedbackCounts
    orders: int


class RoleRequest(BaseModel):
    role: Literal["user", "admin"]


class SuspensionRequest(BaseModel):
    # For the other admins; the person is not shown it.
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


# ── Activity & audit ─────────────────────────────────────────────────────────

class AuthEventRow(BaseModel):
    id: int
    created_at: UtcDatetime
    event: str
    method: Optional[str]
    reason: Optional[str]
    user_id: Optional[str]
    username: Optional[str]
    ip_address: Optional[str]
    user_agent: Optional[str]


class AuthEventPage(BaseModel):
    total: int
    items: List[AuthEventRow]


class AuditRow(BaseModel):
    id: int
    created_at: UtcDatetime
    actor_id: str
    actor_name: Optional[str]
    actor_role: Optional[str]
    action: str
    entity_type: str
    entity_id: Optional[str]
    entity_label: Optional[str]
    # {field: {"from": ..., "to": ...}}; what was asked for, on an export
    changes: dict
    ip_address: Optional[str]
    user_agent: Optional[str]


class AuditPage(BaseModel):
    total: int
    items: List[AuditRow]


# ── Alerts ───────────────────────────────────────────────────────────────────

class AdminAlertRow(BaseModel):
    id: int
    kind: str
    severity: Literal["urgent", "warning"]
    title: str
    body: str
    times: int
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime
    user_id: Optional[str]
    username: Optional[str]
    actor_name: Optional[str]  # who did it, for a change made by an admin
    ip_address: Optional[str]
    resolved_at: Optional[UtcDatetime]
    resolved_by: Optional[str]  # None on a resolved one: it cleared up by itself


class AdminAlertPage(BaseModel):
    total: int
    items: List[AdminAlertRow]


class AdminAlertCount(BaseModel):
    open: int
    urgent: int


# ── API health ───────────────────────────────────────────────────────────────

class ApiTotals(BaseModel):
    requests: int = 0
    errors: int = 0  # the server's fault
    refused: int = 0  # not signed in, not found, not valid
    slow: int = 0  # over a second
    total_ms: int = 0
    max_ms: int = 0


class ApiHealthPoint(ApiTotals):
    start: UtcDatetime
    # False before counting began: unknown, not quiet.
    recorded: bool


class ApiRouteRow(ApiTotals):
    method: str
    route: str


class ApiErrorRow(BaseModel):
    id: int
    created_at: UtcDatetime
    method: str
    route: str
    status: int
    message: Optional[str]


class ApiHealthSummary(BaseModel):
    period: str
    started_at: UtcDatetime
    database_ms: float
    recorded_since: Optional[UtcDatetime]
    totals: ApiTotals
    points: List[ApiHealthPoint]
    routes: List[ApiRouteRow]  # most errors first
    errors: List[ApiErrorRow]  # latest first


# ── AI usage ─────────────────────────────────────────────────────────────────

class AiTotals(BaseModel):
    turns: int = 0  # messages sent to the assistant
    prompt_tokens: int = 0
    completion_tokens: int = 0
    requests: int = 0  # calls to the conversation model
    recipes: int = 0  # calls to the recipe model
    actions: int = 0
    failed: int = 0


class AiUsageDay(AiTotals):
    day: date
    users: int = 0


class AiUsageModelRow(AiTotals):
    model: str
    name: str


class AiUsageUser(AiTotals):
    user_id: str
    username: str
    last_used_at: UtcDatetime


class AiUsageSummary(BaseModel):
    days: int
    totals: AiTotals
    users: int
    # The first message ever recorded; days before it are unknown, not quiet.
    recorded_since: Optional[UtcDatetime]
    by_day: List[AiUsageDay]
    by_model: List[AiUsageModelRow]
    top_users: List[AiUsageUser]


class ActiveWindow(BaseModel):
    people: int
    # The same number of days just before; None if not all of them were recorded.
    previous: Optional[int]
    # False while recording is younger than the window, so the count is a partial one.
    complete: bool


class UsageDay(BaseModel):
    """A day in Nairobi. None means it was not recorded, which is not the same as 0."""

    day: date
    active: Optional[int]
    active_7: Optional[int]  # in the 7 days ending on this one
    active_30: Optional[int]
    signups: Optional[int]


class RetentionCohort(BaseModel):
    week_start: date
    signups: int
    # How many were active in their second week, third week and so on. None where
    # the week is not over for all of them, or came before recording began.
    came_back: List[Optional[int]]


class UsageSummary(BaseModel):
    """Everyone but admins."""

    days: int
    recorded_from: Optional[date]
    total_users: int
    today: ActiveWindow
    last_7: ActiveWindow
    last_30: ActiveWindow
    signups: int
    by_day: List[UsageDay]
    cohorts: List[RetentionCohort]


class CountItem(BaseModel):
    label: str
    count: int


class FoodSignal(BaseModel):
    food_id: str
    name: str
    count: int


class UserStats(BaseModel):
    total_users: int
    admins: int
    with_device: int
    with_meal_plan: int
    on_shared_plan: int
    with_metrics: int
    athletes: int
    households: int
    meals_planned: int
    login_types: List[CountItem]
    subscriptions: List[CountItem]
    plan_types: List[CountItem]
    plan_sources: List[CountItem]
    genders: List[CountItem]
    activity_levels: List[CountItem]
    training_focus: List[CountItem]
    average_age: Optional[float]
    average_tdee: Optional[float]
    feedback: FeedbackCounts
    most_planned: List[FoodSignal]
    most_rejected: List[FoodSignal]


# ── Blends ───────────────────────────────────────────────────────────────────

class BlendIngredient(BaseModel):
    ingredient_id: str
    name: str
    grams_per_reference: float
    optional: bool
    is_perishable: bool
    sealed_separately: bool


class AdminBlend(BaseModel):
    id: str
    name: str
    swahili_name: Optional[str]
    description: Optional[str]
    image_url: Optional[str]
    kit_price: Optional[Decimal]
    reference_portion_grams: int
    macro_nutrient: str
    allergens: List[str]
    suitable_for_conditions: List[str]
    calories: Optional[Calories]
    ingredients: List[BlendIngredient]
    paid_orders: int
    revenue: Decimal
    times_logged: int


class _BlendFields(BaseModel):
    swahili_name: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=255)
    image_url: Optional[str] = Field(default=None, max_length=100)
    # Whole KES; null takes the blend off sale.
    kit_price: Optional[int] = Field(default=None, ge=1, le=100000)
    suitable_for_conditions: Optional[List[str]] = None

    @field_validator("suitable_for_conditions")
    @classmethod
    def known_conditions(cls, value):
        return _check_members(value, MedicalDietaryCondition, "conditions")


class BlendCreateRequest(_BlendFields):
    name: str = Field(min_length=1, max_length=50)
    ingredients: List[IngredientLine] = Field(min_length=1)


class BlendUpdateRequest(_BlendFields):
    name: Optional[str] = Field(default=None, max_length=50)
    ingredients: Optional[List[IngredientLine]] = None


class BlendSettings(BaseModel):
    # BLEND_ORDERS_ENABLED on the server. Admins can always order.
    customer_ordering_enabled: bool


# ── Orders ───────────────────────────────────────────────────────────────────

class OrderStatusRequest(BaseModel):
    status: BlendOrderStatus
    reason: Optional[str] = Field(default=None, max_length=500)


# ── Revenue ──────────────────────────────────────────────────────────────────

class RevenueTotals(BaseModel):
    all_time: float = 0.0
    subscriptions: float = 0.0
    blend_kits: float = 0.0
    # What the kits sold cost to make and deliver, and what was left.
    kit_costs: float = 0.0
    kit_profit: float = 0.0
    this_month: float = 0.0
    last_month: float = 0.0


class MonthRevenue(BaseModel):
    month: str
    subscriptions: float = 0.0
    blend_kits: float = 0.0
    total: float = 0.0
    new_subscriptions: int = 0
    renewals: int = 0
    plan_changes: int = 0
    kit_orders: int = 0
    kit_costs: float = 0.0
    kit_profit: float = 0.0


class SubscriptionRow(BaseModel):
    user_id: str
    username: Optional[str]
    email: Optional[str]
    plan: Optional[str]
    billing_cycle: Optional[str]
    price: float
    status: Optional[str]
    outlook: str
    auto_renew: bool
    start_date: Optional[datetime]
    end_date: Optional[datetime]
    days_left: Optional[int]
    payments: int
    lifetime_value: float


class PlanRevenue(BaseModel):
    membership_id: str
    name: str
    billing_cycle: Optional[str]
    price: float
    is_active: bool
    active_subscribers: int
    revenue: float


class RevenueSummary(BaseModel):
    currency: str
    totals: RevenueTotals
    months: List[MonthRevenue]
    mrr: float
    paying_subscribers: int
    subscription_status: List[CountItem]
    window_days: int
    upcoming: List[SubscriptionRow]
    expected_renewal_revenue: float
    lapsed: List[SubscriptionRow]
    trials_started: int
    trials_converted: int
    plans: List[PlanRevenue]
    failed_payments: int
    failed_amount: float


class PaymentRow(BaseModel):
    id: str
    date: Optional[datetime]
    user_id: str
    username: Optional[str]
    kind: str
    item: Optional[str]
    type: Optional[str]
    amount: float
    currency: str
    status: Optional[str]
    method: Optional[str]
    reference: Optional[str]
    failure_reason: Optional[str]


# ── Costing ──────────────────────────────────────────────────────────────────

class IngredientCostRow(BaseModel):
    food_id: str
    name: str
    image_url: Optional[str]
    is_perishable: bool
    is_plannable: bool
    # KES per kg now: the food's own price, or worked out from its recipe.
    cost_per_kg: Optional[float]
    source: str  # direct | recipe | missing
    effective_from: Optional[datetime]
    supplier: Optional[str]
    price_changes: int
    used_in: List[str]


class IngredientCostRequest(BaseModel):
    cost_per_kg: float = Field(gt=0, le=1_000_000)
    # Defaults to now. A past date re-costs orders paid since; a future one waits.
    effective_from: Optional[datetime] = None
    supplier: Optional[str] = Field(default=None, max_length=80)
    note: Optional[str] = Field(default=None, max_length=255)


class CostHistoryRow(BaseModel):
    id: str
    cost_per_kg: float
    effective_from: datetime
    supplier: Optional[str]
    note: Optional[str]
    created_at: Optional[datetime]


class CostItemRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    amount: float = Field(ge=0, le=1_000_000)
    basis: Literal["per_kit", "percent_of_price"]
    is_active: bool = True


class CostItemRow(CostItemRequest):
    id: str


class CostingSettings(BaseModel):
    target_margin_percent: float = Field(ge=0, lt=100)


class KitCostLine(BaseModel):
    food_id: str
    name: str
    grams: float
    cost_per_kg: Optional[float]
    source: str  # direct | recipe | missing | fresh
    cost: float
    optional: bool


class BlendCosting(BaseModel):
    blend_id: str
    name: str
    image_url: Optional[str]
    kit_price: Optional[float]
    lines: List[KitCostLine]
    ingredients_cost: float
    per_kit: List[dict]
    percent: List[dict]
    total_cost: float
    margin: Optional[float]
    margin_percent: Optional[float]
    target_margin_percent: float
    below_target: bool
    suggested_price: Optional[int]
    missing: List[str]
    paid_orders: int
    realised_revenue: float
    realised_cost: float
    realised_profit: float
