"""Admin API, phase 2: blends, orders and delivery, revenue."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from controllers.admin_revenue_controller import AdminRevenueController
from controllers.helpers import push
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.food_model import FoodModel, MealTypeEnum
from models.membership_model import MembershipModel
from models.models import Base
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from routes import admin_routes
from utils.enums import (
    BillingCycle,
    BlendOrderStatus,
    MembershipType,
    PaymentMethod,
    PaymentStatus,
    SubscriptionStatus,
)
from utils.jwt_utils import create_access_token

ADMIN = {"user_id": "u-admin", "username": "boss", "role": "admin"}
NOW = datetime(2026, 11, 21, 9, 0)


def auth():
    return {"Authorization": f"Bearer {create_access_token(ADMIN)}"}


def food(id, name, kcal, carbs=0.0, protein=0.0, fat=0.0, **kw):
    f = FoodModel(id=id, name=name, macro_nutrient="Carbohydrate", meal_type=MealTypeEnum.BREAKFAST, **kw)
    f.calories = CalorieModel(total=kcal, breakdown={
        "carbohydrate": {"amount": carbs, "calories": carbs * 4, "unit": "g"},
        "protein": {"amount": protein, "calories": protein * 4, "unit": "g"},
        "fat": {"amount": fat, "calories": fat * 9, "unit": "g"},
    })
    return f


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id="u-admin", username="boss", email="boss@x.ke", role="admin"),
        UserModel(id="u-ann", username="ann", email="ann@x.ke"),
        UserModel(id="u-ben", username="ben", email="ben@x.ke"),
        UserModel(id="u-cat", username="cat", email="cat@x.ke"),
    ])
    # Reference portion 100 g, so nutrition per gram is kcal/100.
    session.add_all([
        food("f-oats", "Oats", 380, carbs=66, protein=13, fat=7, allergens=["gluten"]),
        food("f-milk", "Milk", 60, carbs=5, protein=3, fat=3, allergens=["dairy"], is_perishable=True),
        food("f-pb", "Peanut Butter", 590, carbs=20, protein=25, fat=50, allergens=["peanuts"]),
    ])
    session.add_all([
        MembershipModel(id="m-plus", membership_type=MembershipType.PLUS, membership_name="Plus",
                        membership_price=300, billing_cycle=BillingCycle.MONTHLY, features={}),
        MembershipModel(id="m-year", membership_type=MembershipType.PLUS_ANNUALY, membership_name="Plus Annual",
                        membership_price=3000, billing_cycle=BillingCycle.ANNUAL, features={}),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(push, "send_push", lambda *a, **k: True)
    app = FastAPI()
    app.include_router(admin_routes.router)
    app.dependency_overrides[admin_routes.get_db_connection] = lambda: db
    return TestClient(app)


# ── Blends ──

def create_blend(client, **extra):
    return client.post("/admin/blends", headers=auth(), json={
        "name": "Nguvu", "kit_price": 450, "ingredients": [
            {"ingredient_id": "f-oats", "grams_per_reference": 50},
            {"ingredient_id": "f-milk", "grams_per_reference": 200},
        ], **extra,
    })


def test_create_blend_derives_nutrition_from_its_recipe(client):
    response = create_blend(client)
    assert response.status_code == 201
    blend = response.json()
    # 50 g oats (190 kcal) + 200 g milk (120 kcal)
    assert blend["calories"]["total"] == 310
    assert blend["reference_portion_grams"] == 250
    assert blend["allergens"] == ["dairy", "gluten"]
    assert blend["kit_price"] == "450.00"
    milk = next(i for i in blend["ingredients"] if i["name"] == "Milk")
    assert milk["is_perishable"] is True


def test_changing_the_recipe_recomputes_and_price_can_be_cleared(client):
    blend_id = create_blend(client).json()["id"]
    response = client.patch(f"/admin/blends/{blend_id}", headers=auth(), json={
        "kit_price": None,
        "ingredients": [
            {"ingredient_id": "f-oats", "grams_per_reference": 50},
            {"ingredient_id": "f-pb", "grams_per_reference": 20, "optional": True},
        ],
    })
    blend = response.json()
    assert response.status_code == 200
    assert blend["kit_price"] is None
    assert blend["calories"]["total"] == 308  # 190 + 118
    assert blend["allergens"] == ["gluten", "peanuts"]


def test_blend_cannot_contain_a_blend_or_be_deleted_once_ordered(client, db):
    blend_id = create_blend(client).json()["id"]
    nested = client.post("/admin/blends", headers=auth(), json={
        "name": "Double", "ingredients": [{"ingredient_id": blend_id, "grams_per_reference": 10}],
    })
    assert nested.status_code == 422
    db.add(make_order(blend_id, BlendOrderStatus.DELIVERED))
    db.commit()
    assert client.delete(f"/admin/blends/{blend_id}", headers=auth()).status_code == 409
    listed = client.get("/admin/blends", headers=auth()).json()
    assert listed[0]["paid_orders"] == 1 and listed[0]["revenue"] == "450.00"


def test_unordered_blend_can_be_deleted(client):
    blend_id = create_blend(client).json()["id"]
    assert client.delete(f"/admin/blends/{blend_id}", headers=auth()).status_code == 204
    assert client.get(f"/admin/blends/{blend_id}", headers=auth()).status_code == 404


def test_plain_foods_are_not_blends(client):
    assert client.get("/admin/blends/f-oats", headers=auth()).status_code == 404


# ── Orders ──

def make_order(blend_id, status, user="u-ann", **kw):
    return BlendOrderModel(
        user_id=user, blend_food_id=blend_id, status=status, blend_name="Nguvu", slot="post",
        scale=1.0, kcal=310, macros={}, packed_items=[{"name": "Oats", "food_id": "f-oats", "grams": 50}],
        buy_fresh=[], instructions=[], container_ml=500, amount=Decimal("450"), currency="KES",
        delivery_address="Kilimani", contact_phone="0700000000",
        delivery_window_start=NOW + timedelta(days=1), delivery_window_end=NOW + timedelta(days=1, hours=2),
        paid_at=NOW, **kw,
    )


def test_open_orders_and_customers(client, db):
    blend_id = create_blend(client).json()["id"]
    db.add_all([
        make_order(blend_id, BlendOrderStatus.CONFIRMED),
        make_order(blend_id, BlendOrderStatus.DELIVERED, user="u-ben"),
        make_order(blend_id, BlendOrderStatus.AWAITING_PAYMENT, user="u-cat"),
    ])
    db.commit()
    open_orders = client.get("/admin/orders", headers=auth()).json()
    assert [o["customer"]["username"] for o in open_orders] == ["ann"]
    assert len(client.get("/admin/orders", params={"view": "all"}, headers=auth()).json()) == 3
    found = client.get("/admin/orders", params={"view": "all", "search": "BEN"}, headers=auth()).json()
    assert [o["status"] for o in found] == ["delivered"]
    assert client.get("/admin/orders", params={"view": "lost"}, headers=auth()).status_code == 422


def test_status_moves_follow_the_order_rules(client, db):
    blend_id = create_blend(client).json()["id"]
    order = make_order(blend_id, BlendOrderStatus.CONFIRMED)
    db.add(order)
    db.commit()
    url = f"/admin/orders/{order.id}/status"
    # Straight to delivered skips dispatch.
    assert client.post(url, headers=auth(), json={"status": "delivered"}).status_code == 409
    moved = client.post(url, headers=auth(), json={"status": "out_for_delivery"})
    assert moved.status_code == 200 and moved.json()["dispatched_at"]
    # A cancellation needs a reason the customer can be told.
    assert client.post(url, headers=auth(), json={"status": "cancelled"}).status_code == 422
    cancelled = client.post(url, headers=auth(), json={"status": "cancelled", "reason": "Rider unavailable"})
    assert cancelled.json()["status"] == "cancelled"
    assert "refund" in cancelled.json()["message"]


def test_holidays_can_be_added_listed_and_removed(client):
    day = (NOW + timedelta(days=400)).date()
    # More than a year out is outside the list, but can still be closed.
    soon = (datetime.utcnow() + timedelta(days=10)).date()
    while soon.weekday() == 6:
        soon += timedelta(days=1)
    added = client.post("/admin/holidays", headers=auth(), json={"holiday_date": soon.isoformat(), "name": "Staff day"})
    assert added.status_code == 201, added.json()
    listed = client.get("/admin/holidays", headers=auth()).json()
    assert {"date": soon.isoformat(), "name": "Staff day", "source": "admin"} in listed
    assert client.delete(f"/admin/holidays/{soon.isoformat()}", headers=auth()).status_code == 204
    assert client.delete(f"/admin/holidays/{day.isoformat()}", headers=auth()).status_code == 404


# ── Revenue ──

def pay(db, user, amount, when, membership="m-plus", order=None, status=PaymentStatus.COMPLETED):
    db.add(PaymentHistoryModel(
        user_id=user, membership_id=None if order else membership, blend_order_id=order,
        payment_method=PaymentMethod.MPESA, payment_status=status, amount=amount, currency="KES",
        payment_date=when, created_at=when,
    ))


def sub(db, user, status, end, membership="m-plus", auto_renew=True, trial=False):
    db.add(SubscriptionModel(
        user_id=user, membership_id=membership, subscription_status=status,
        payment_method=PaymentMethod.MPESA, amount_paid=300, currency="KES",
        subscription_start_date=end - timedelta(days=30), subscription_end_date=end,
        auto_renew=auto_renew, trial_used=trial, created_at=NOW - timedelta(days=60),
    ))


@pytest.fixture
def ledger(db, client):
    blend_id = create_blend(client).json()["id"]
    order = make_order(blend_id, BlendOrderStatus.DELIVERED, user="u-cat")
    db.add(order)
    db.flush()
    # ann: new in September, renewed October and November.
    pay(db, "u-ann", 300, datetime(2026, 9, 5))
    pay(db, "u-ann", 300, datetime(2026, 10, 5))
    pay(db, "u-ann", 300, datetime(2026, 11, 5))
    # ben: new on monthly in October, moved to annual in November.
    pay(db, "u-ben", 300, datetime(2026, 10, 10))
    pay(db, "u-ben", 3000, datetime(2026, 11, 10), membership="m-year")
    # cat: a kit, and a failed subscription attempt.
    pay(db, "u-cat", 450, datetime(2026, 11, 12), order=order.id)
    pay(db, "u-cat", 300, NOW - timedelta(days=2), status=PaymentStatus.FAILED)

    sub(db, "u-ann", SubscriptionStatus.ACTIVE, NOW + timedelta(days=14))
    sub(db, "u-ben", SubscriptionStatus.ACTIVE, NOW + timedelta(days=355), membership="m-year")
    sub(db, "u-cat", SubscriptionStatus.TRIAL, NOW + timedelta(days=3), auto_renew=False, trial=True)
    sub(db, "u-admin", SubscriptionStatus.EXPIRED, NOW - timedelta(days=5))
    db.commit()
    return db


def test_revenue_summary(ledger):
    s = AdminRevenueController().summary(ledger, months=3, window_days=30, now=NOW)
    assert s.totals.all_time == 4650
    assert (s.totals.subscriptions, s.totals.blend_kits) == (4200, 450)
    assert (s.totals.this_month, s.totals.last_month) == (3750, 600)

    months = {m.month: m for m in s.months}
    assert list(months) == ["2026-09", "2026-10", "2026-11"]
    assert (months["2026-09"].new_subscriptions, months["2026-09"].renewals) == (1, 0)
    assert (months["2026-10"].new_subscriptions, months["2026-10"].renewals) == (1, 1)
    nov = months["2026-11"]
    assert (nov.renewals, nov.plan_changes, nov.kit_orders, nov.total) == (1, 1, 1, 3750)

    # 300/month + 3000/12
    assert s.mrr == 550
    assert s.paying_subscribers == 2
    assert [r.username for r in s.upcoming] == ["cat", "ann"]
    assert [r.outlook for r in s.upcoming] == ["trial ends", "due to renew"]
    assert s.expected_renewal_revenue == 300
    assert [r.username for r in s.lapsed] == ["boss"]
    assert (s.trials_started, s.trials_converted) == (1, 0)
    assert (s.failed_payments, s.failed_amount) == (1, 300)
    plans = {p.name: p for p in s.plans}
    assert (plans["Plus"].active_subscribers, plans["Plus"].revenue) == (1, 1200)
    assert (plans["Plus Annual"].active_subscribers, plans["Plus Annual"].revenue) == (1, 3000)


def test_revenue_endpoints(client, ledger):
    assert client.get("/admin/revenue", headers=auth()).status_code == 200
    payments = client.get("/admin/revenue/payments", params={"kind": "subscription", "status": "completed"},
                          headers=auth()).json()
    assert [(p["username"], p["type"]) for p in payments][:2] == [("ben", "plan change"), ("ann", "renewal")]
    kits = client.get("/admin/revenue/payments", params={"kind": "blend kit"}, headers=auth()).json()
    assert kits[0]["item"] == "Nguvu"
    subs = client.get("/admin/revenue/subscriptions", headers=auth()).json()
    ann = next(r for r in subs if r["username"] == "ann")
    assert (ann["payments"], ann["lifetime_value"], ann["plan"]) == (3, 900, "Plus")
    assert [r["username"] for r in client.get("/admin/revenue/subscriptions", params={"status": "trial"},
                                              headers=auth()).json()] == ["cat"]
