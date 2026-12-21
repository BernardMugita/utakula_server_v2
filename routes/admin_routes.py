"""The admin site's API: /admin/*, every route behind require_admin.

Plain REST resources rather than the app's POST-everything envelope, because
this client is new and nothing depends on the old shape. The app's own routes
are untouched.
"""

from datetime import date, datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.admin_activity_controller import AdminActivityController, AuditFilters
from controllers.admin_ai_controller import AdminAiController
from controllers.admin_alert_controller import AdminAlertController
from controllers.admin_blend_controller import AdminBlendController
from controllers.admin_costing_controller import AdminCostingController
from controllers.admin_food_controller import AdminFoodController
from controllers.admin_health_controller import AdminHealthController
from controllers.admin_order_controller import AdminOrderController
from controllers.admin_revenue_controller import AdminRevenueController
from controllers.admin_usage_controller import AdminUsageController
from controllers.admin_user_controller import AdminUserController
from schemas.admin_schema import (
    AdminAlertCount,
    AdminAlertPage,
    AdminAlertRow,
    AdminBlend,
    AdminFood,
    AdminFoodDetail,
    AdminUserDetail,
    AdminUserRow,
    AiUsageSummary,
    ApiHealthSummary,
    AuditPage,
    AuthEventPage,
    BlendCosting,
    BlendCreateRequest,
    CostHistoryRow,
    CostingSettings,
    CostItemRequest,
    CostItemRow,
    IngredientCostRequest,
    IngredientCostRow,
    BlendSettings,
    BlendUpdateRequest,
    FoodCreateRequest,
    FoodOptions,
    FoodUpdateRequest,
    IngredientsRequest,
    OrderStatusRequest,
    PaymentRow,
    RevenueSummary,
    RoleRequest,
    SubscriptionRow,
    SuspensionRequest,
    UsageSummary,
    UserStats,
)
from schemas.blend_order_schema import AdminHolidayRequest
from utils.auth_dependency import require_admin

router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(require_admin)])
foods = AdminFoodController()
users = AdminUserController()
blends = AdminBlendController()
orders = AdminOrderController()
revenue = AdminRevenueController()
costing = AdminCostingController()
activity = AdminActivityController()
ai = AdminAiController()
alerts = AdminAlertController()
health = AdminHealthController()
usage = AdminUsageController()


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/me")
def me(current_user: dict = Depends(require_admin)):
    """Who the token belongs to; the site calls it to confirm admin access."""
    return {"user_id": current_user["user_id"], "username": current_user.get("username"),
            "role": current_user.get("role")}


# ── Foods ──

@router.get("/foods/options", response_model=FoodOptions)
def food_options():
    return foods.options()


@router.get("/foods", response_model=List[AdminFood])
def list_foods(db: Session = Depends(get_db_connection)):
    return foods.list_foods(db)


@router.post("/foods", response_model=AdminFoodDetail, status_code=status.HTTP_201_CREATED)
def create_food(request: FoodCreateRequest, db: Session = Depends(get_db_connection)):
    return foods.create_food(db, request)


@router.get("/foods/{food_id}", response_model=AdminFoodDetail)
def get_food(food_id: str, db: Session = Depends(get_db_connection)):
    return foods.get_food(db, food_id)


@router.patch("/foods/{food_id}", response_model=AdminFoodDetail)
def update_food(food_id: str, request: FoodUpdateRequest, db: Session = Depends(get_db_connection)):
    return foods.update_food(db, food_id, request)


@router.put("/foods/{food_id}/ingredients", response_model=AdminFoodDetail)
def set_ingredients(food_id: str, request: IngredientsRequest, db: Session = Depends(get_db_connection)):
    return foods.set_ingredients(db, food_id, request)


@router.delete("/foods/{food_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_food(food_id: str, db: Session = Depends(get_db_connection)):
    foods.delete_food(db, food_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Users ──

@router.get("/users/stats", response_model=UserStats)
def user_stats(db: Session = Depends(get_db_connection)):
    return users.stats(db)


@router.get("/users", response_model=List[AdminUserRow])
def list_users(search: Optional[str] = Query(default=None, max_length=100),
               sort: Literal["name", "created_at", "last_login_at", "last_active_at"] = "name",
               db: Session = Depends(get_db_connection)):
    return users.list_users(db, search, sort)


@router.get("/users/{user_id}", response_model=AdminUserDetail)
def get_user(user_id: str, db: Session = Depends(get_db_connection)):
    return users.get_user(db, user_id)


@router.patch("/users/{user_id}/role", response_model=AdminUserRow)
def set_role(user_id: str, request: RoleRequest, db: Session = Depends(get_db_connection),
             current_user: dict = Depends(require_admin)):
    return users.set_role(db, user_id, request, current_user)


@router.put("/users/{user_id}/suspension", response_model=AdminUserRow)
def suspend_user(user_id: str, request: SuspensionRequest, db: Session = Depends(get_db_connection),
                 current_user: dict = Depends(require_admin)):
    return users.suspend(db, user_id, request, current_user)


@router.delete("/users/{user_id}/suspension", response_model=AdminUserRow)
def restore_user(user_id: str, db: Session = Depends(get_db_connection)):
    return users.restore(db, user_id)


# ── Alerts ──

@router.get("/alerts", response_model=AdminAlertPage)
def list_alerts(resolved: bool = False,
                limit: int = Query(default=50, ge=1, le=200),
                offset: int = Query(default=0, ge=0),
                db: Session = Depends(get_db_connection)):
    """Those still open, urgent first; or with ``resolved`` those dealt with, latest first."""
    return alerts.list_alerts(db, resolved, limit, offset)


@router.get("/alerts/count", response_model=AdminAlertCount)
def count_alerts(db: Session = Depends(get_db_connection)):
    return alerts.count(db)


@router.put("/alerts/{alert_id}/resolution", response_model=AdminAlertRow)
def resolve_alert(alert_id: int, db: Session = Depends(get_db_connection),
                  current_user: dict = Depends(require_admin)):
    return alerts.resolve(db, alert_id, current_user)


@router.delete("/alerts/{alert_id}/resolution", response_model=AdminAlertRow)
def reopen_alert(alert_id: int, db: Session = Depends(get_db_connection)):
    return alerts.reopen(db, alert_id)


# ── API health ──

@router.get("/api-health", response_model=ApiHealthSummary)
def api_health_summary(period: Literal["day", "week", "month"] = "day",
                       db: Session = Depends(get_db_connection)):
    """Requests, errors and slow answers. Counts are saved once a minute."""
    return health.summary(db, period)


# ── Usage ──

@router.get("/usage", response_model=UsageSummary)
def app_usage(days: int = Query(default=30, ge=1, le=90), db: Session = Depends(get_db_connection)):
    """Active people, sign-ups and who came back. The last ``days`` days in Nairobi, today included."""
    return usage.summary(db, days)


# ── AI usage ──

@router.get("/ai-usage", response_model=AiUsageSummary)
def ai_usage(days: int = Query(default=30, ge=1, le=90), db: Session = Depends(get_db_connection)):
    """The last ``days`` days in Nairobi, today included."""
    return ai.summary(db, days)


# ── Sign-ins and the audit log ──

@router.get("/auth-events", response_model=AuthEventPage)
def auth_events(user_id: Optional[str] = Query(default=None, max_length=36),
                event: Optional[str] = Query(default=None, max_length=40),
                ip_address: Optional[str] = Query(default=None, max_length=45),
                since: Optional[datetime] = None,
                until: Optional[datetime] = None,
                limit: int = Query(default=50, ge=1, le=200),
                offset: int = Query(default=0, ge=0),
                db: Session = Depends(get_db_connection)):
    """Sign-ins, failed attempts, signups and resets, newest first."""
    return activity.auth_events(db, user_id, event, ip_address, since, until, limit, offset)


def audit_filters(actor_id: Optional[str] = Query(default=None, max_length=36),
                  action: Optional[str] = Query(default=None, max_length=20),
                  entity_type: Optional[str] = Query(default=None, max_length=40),
                  entity_id: Optional[str] = Query(default=None, max_length=40),
                  search: Optional[str] = Query(default=None, max_length=100),
                  since: Optional[datetime] = None,
                  until: Optional[datetime] = None) -> AuditFilters:
    return AuditFilters(actor_id, action, entity_type, entity_id, search, since, until)


@router.get("/audit-log", response_model=AuditPage)
def audit_log(filters: AuditFilters = Depends(audit_filters),
              limit: int = Query(default=50, ge=1, le=200),
              offset: int = Query(default=0, ge=0),
              db: Session = Depends(get_db_connection)):
    """Who changed what, newest first. Give entity_type and entity_id for one thing's history."""
    return activity.audit_log(db, filters, limit, offset)


@router.get("/audit-log/export")
def export_audit_log(filters: AuditFilters = Depends(audit_filters),
                     db: Session = Depends(get_db_connection)):
    """The same rows as a CSV file."""
    return Response(
        activity.export_csv(db, filters), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )


# ── Blends ──

@router.get("/blends/settings", response_model=BlendSettings)
def blend_settings():
    return blends.settings()


@router.get("/blends", response_model=List[AdminBlend])
def list_blends(db: Session = Depends(get_db_connection)):
    return blends.list_blends(db)


@router.post("/blends", response_model=AdminBlend, status_code=status.HTTP_201_CREATED)
def create_blend(request: BlendCreateRequest, db: Session = Depends(get_db_connection)):
    return blends.create_blend(db, request)


@router.get("/blends/{blend_id}", response_model=AdminBlend)
def get_blend(blend_id: str, db: Session = Depends(get_db_connection)):
    return blends.get_blend(db, blend_id)


@router.patch("/blends/{blend_id}", response_model=AdminBlend)
def update_blend(blend_id: str, request: BlendUpdateRequest, db: Session = Depends(get_db_connection)):
    return blends.update_blend(db, blend_id, request)


@router.delete("/blends/{blend_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_blend(blend_id: str, db: Session = Depends(get_db_connection)):
    blends.delete_blend(db, blend_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Orders & delivery ──

@router.get("/orders")
def list_orders(view: str = Query(default="open", max_length=30),
                search: Optional[str] = Query(default=None, max_length=100),
                db: Session = Depends(get_db_connection)):
    """``view``: open (paid, not yet delivered), all, or a single status."""
    return orders.list_orders(db, view, search)


@router.get("/orders/{order_id}")
def get_order(order_id: str, db: Session = Depends(get_db_connection)):
    return orders.get_order(db, order_id)


@router.post("/orders/{order_id}/status")
def set_order_status(order_id: str, request: OrderStatusRequest,
                     db: Session = Depends(get_db_connection),
                     current_user: dict = Depends(require_admin)):
    return orders.set_status(db, order_id, request, current_user)


@router.get("/holidays")
def list_holidays(db: Session = Depends(get_db_connection),
                  current_user: dict = Depends(require_admin)):
    return orders.holidays(db, current_user)


@router.post("/holidays", status_code=status.HTTP_201_CREATED)
def add_holiday(request: AdminHolidayRequest, db: Session = Depends(get_db_connection),
                current_user: dict = Depends(require_admin)):
    return orders.add_holiday(db, request, current_user)


@router.delete("/holidays/{holiday_date}", status_code=status.HTTP_204_NO_CONTENT)
def remove_holiday(holiday_date: date, db: Session = Depends(get_db_connection),
                   current_user: dict = Depends(require_admin)):
    orders.remove_holiday(db, holiday_date, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Revenue ──

@router.get("/revenue", response_model=RevenueSummary)
def revenue_summary(months: int = Query(default=12, ge=1, le=36),
                    window: int = Query(default=30, ge=1, le=365),
                    db: Session = Depends(get_db_connection)):
    return revenue.summary(db, months=months, window_days=window)


@router.get("/revenue/payments", response_model=List[PaymentRow])
def revenue_payments(kind: Optional[Literal["subscription", "blend kit"]] = None,
                     status_filter: Optional[Literal["pending", "completed", "failed", "refunded"]] = Query(
                         default=None, alias="status"),
                     limit: int = Query(default=200, ge=1, le=1000),
                     db: Session = Depends(get_db_connection)):
    return revenue.payments(db, kind=kind, status=status_filter, limit=limit)


@router.get("/revenue/subscriptions", response_model=List[SubscriptionRow])
def revenue_subscriptions(status_filter: Optional[str] = Query(default=None, alias="status", max_length=20),
                          db: Session = Depends(get_db_connection)):
    return revenue.subscriptions(db, status=status_filter)


# ── Costing ──

@router.get("/costing/settings", response_model=CostingSettings)
def costing_settings(db: Session = Depends(get_db_connection)):
    return costing.settings(db)


@router.put("/costing/settings", response_model=CostingSettings)
def save_costing_settings(request: CostingSettings, db: Session = Depends(get_db_connection)):
    return costing.save_settings(db, request)


@router.get("/costing/blends", response_model=List[BlendCosting])
def blend_costing(db: Session = Depends(get_db_connection)):
    return costing.blends(db)


@router.get("/costing/ingredients", response_model=List[IngredientCostRow])
def ingredient_costs(scope: Literal["blends", "all"] = "blends", db: Session = Depends(get_db_connection)):
    """``blends``: foods that end up in a blend, plus any already priced. ``all``: every food."""
    return costing.ingredients(db, scope)


@router.get("/costing/ingredients/{food_id}/history", response_model=List[CostHistoryRow])
def ingredient_cost_history(food_id: str, db: Session = Depends(get_db_connection)):
    return costing.history(db, food_id)


@router.post("/costing/ingredients/{food_id}", response_model=List[CostHistoryRow],
             status_code=status.HTTP_201_CREATED)
def set_ingredient_cost(food_id: str, request: IngredientCostRequest, db: Session = Depends(get_db_connection)):
    """Record a new price. Earlier prices stay, so past orders keep their cost."""
    return costing.set_cost(db, food_id, request)


@router.delete("/costing/prices/{cost_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ingredient_cost(cost_id: str, db: Session = Depends(get_db_connection)):
    costing.delete_cost(db, cost_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/costing/items", response_model=List[CostItemRow])
def cost_items(db: Session = Depends(get_db_connection)):
    return costing.items(db)


@router.post("/costing/items", response_model=CostItemRow, status_code=status.HTTP_201_CREATED)
def create_cost_item(request: CostItemRequest, db: Session = Depends(get_db_connection)):
    return costing.create_item(db, request)


@router.put("/costing/items/{item_id}", response_model=CostItemRow)
def update_cost_item(item_id: str, request: CostItemRequest, db: Session = Depends(get_db_connection)):
    return costing.update_item(db, item_id, request)


@router.delete("/costing/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_cost_item(item_id: str, db: Session = Depends(get_db_connection)):
    costing.delete_item(db, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
