"""Costing: ingredient prices over time, per-kit costs, blend margins, kit profit."""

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
from controllers.helpers.costing import Costing
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.costing_model import CostItemModel, IngredientCostModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.models import Base
from models.payment_history_model import PaymentHistoryModel
from models.user_model import UserModel
from routes import admin_routes
from utils.enums import BlendOrderStatus, PaymentMethod, PaymentStatus
from utils.jwt_utils import create_access_token

ADMIN = {"user_id": "u-admin", "username": "boss", "role": "admin"}
NOW = datetime.utcnow().replace(microsecond=0)


def auth():
    return {"Authorization": f"Bearer {create_access_token(ADMIN)}"}


def food(id, name, **kw):
    f = FoodModel(id=id, name=name, macro_nutrient="Carbohydrate", meal_type=MealTypeEnum.BREAKFAST, **kw)
    f.calories = CalorieModel(total=100, breakdown={})
    return f


def price(food_id, per_kg, days_ago=30):
    return IngredientCostModel(food_id=food_id, cost_per_kg=per_kg, effective_from=NOW - timedelta(days=days_ago))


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
        food("oats", "Oats"),
        food("pb", "Peanut Butter"),
        food("nuts", "Groundnuts"),
        food("milk", "Milk", is_perishable=True),
        food("chia", "Chia Seeds"),
        food("nguvu", "Nguvu", role="blend", kit_price=Decimal("400"), reference_portion_grams=330),
    ])
    session.flush()
    # Peanut butter is made from groundnuts: 100 g of it is 95 g of nuts.
    session.add(FoodIngredientModel(food_id="pb", ingredient_id="nuts", grams_per_reference=95))
    session.add_all([
        FoodIngredientModel(food_id="nguvu", ingredient_id="oats", grams_per_reference=60),
        FoodIngredientModel(food_id="nguvu", ingredient_id="pb", grams_per_reference=20),
        FoodIngredientModel(food_id="nguvu", ingredient_id="milk", grams_per_reference=250),
    ])
    session.add_all([price("oats", 200), price("nuts", 400), price("milk", 120)])
    session.add_all([
        CostItemModel(name="Container", amount=30, basis="per_kit"),
        CostItemModel(name="Delivery", amount=100, basis="per_kit"),
        CostItemModel(name="M-PESA", amount=1.5, basis="percent_of_price"),
        CostItemModel(name="Old label", amount=99, basis="per_kit", is_active=False),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(admin_routes.router)
    app.dependency_overrides[admin_routes.get_db_connection] = lambda: db
    return TestClient(app)


# ── The arithmetic ──

def test_food_costs_come_from_a_price_or_a_recipe(db):
    c = Costing(db)
    assert c.cost_per_gram("oats") == (0.2, "direct")
    # 95 g of nuts at 0.4/g, for a 100 g portion
    per_gram, source = c.cost_per_gram("pb")
    assert (round(per_gram, 3), source) == (0.38, "recipe")
    assert c.cost_per_gram("chia") == (None, "missing")


def test_blend_cost_leaves_out_what_the_customer_buys_fresh(db):
    c = Costing(db)
    cost = c.blend(db.get(FoodModel, "nguvu"))
    # oats 60 g × 0.2 = 12, peanut butter 20 g × 0.38 = 7.6; milk is bought fresh
    assert cost.ingredients == 19.6
    assert [l.source for l in cost.lines] == ["direct", "recipe", "fresh"]
    # + 30 container + 100 delivery + 1.5% of 400; the inactive label is ignored
    assert cost.total == 155.6
    assert round(cost.margin_percent, 1) == 61.1
    # (19.6 + 130) / (1 − 0.40 − 0.015) = 255.7 → up to the next KES 10
    assert c.suggested_price(cost, 40) == 260


def test_a_missing_price_is_reported_not_hidden(db):
    db.add(FoodIngredientModel(food_id="nguvu", ingredient_id="chia", grams_per_reference=10))
    db.commit()
    cost = Costing(db).blend(db.get(FoodModel, "nguvu"))
    assert cost.missing == ["Chia Seeds"]


def order_paid(days_ago, amount=400, grams=60):
    return BlendOrderModel(
        user_id="u-ann", blend_food_id="nguvu", status=BlendOrderStatus.DELIVERED, blend_name="Nguvu",
        slot="post", scale=1.0, kcal=300, macros={}, packed_items=[{"name": "Oats", "food_id": "oats", "grams": grams}],
        buy_fresh=[], instructions=[], warnings=[], container_ml=500, amount=Decimal(str(amount)), currency="KES",
        delivery_address="Kilimani", contact_phone="0700000000", paid_at=NOW - timedelta(days=days_ago),
    )


def test_an_order_keeps_the_price_from_the_day_it_was_paid(db):
    old = order_paid(days_ago=10)
    db.add(old)
    db.add(price("oats", 300, days_ago=5))  # oats went up after the order
    db.commit()
    c = Costing(db, history=True)
    # 60 g × 0.2 + 130 + 1.5% × 400 = 148
    assert c.order(old).total == 148.0
    assert Costing(db).blend(db.get(FoodModel, "nguvu")).ingredients == 25.6  # 60 × 0.3 + 7.6 now


def test_revenue_counts_what_kits_cost(db):
    order = order_paid(days_ago=1)
    db.add(order)
    db.flush()
    db.add(PaymentHistoryModel(user_id="u-ann", blend_order_id=order.id, payment_method=PaymentMethod.MPESA,
                               payment_status=PaymentStatus.COMPLETED, amount=400, currency="KES",
                               payment_date=NOW - timedelta(days=1), created_at=NOW - timedelta(days=1)))
    db.commit()
    s = AdminRevenueController().summary(db, months=2, now=NOW)
    assert (s.totals.blend_kits, s.totals.kit_costs, s.totals.kit_profit) == (400, 148, 252)
    assert sum(m.kit_profit for m in s.months) == 252


# ── The endpoints ──

def test_blend_costing_endpoint(client, db):
    db.add(order_paid(days_ago=3))
    db.commit()
    [nguvu] = client.get("/admin/costing/blends", headers=auth()).json()
    assert (nguvu["total_cost"], nguvu["margin"], nguvu["below_target"]) == (155.6, 244.4, False)
    assert nguvu["suggested_price"] == 260
    assert (nguvu["paid_orders"], nguvu["realised_profit"]) == (1, 252.0)
    client.put("/admin/costing/settings", headers=auth(), json={"target_margin_percent": 70})
    [nguvu] = client.get("/admin/costing/blends", headers=auth()).json()
    assert nguvu["below_target"] is True and nguvu["target_margin_percent"] == 70


def test_ingredient_list_and_price_history(client):
    rows = {r["name"]: r for r in client.get("/admin/costing/ingredients", headers=auth()).json()}
    # Everything that ends up in a blend, at any depth, and nothing else.
    assert set(rows) == {"Oats", "Peanut Butter", "Groundnuts", "Milk"}
    assert rows["Groundnuts"]["used_in"] == ["Nguvu"]
    assert rows["Peanut Butter"]["source"] == "recipe"
    all_rows = client.get("/admin/costing/ingredients", params={"scope": "all"}, headers=auth()).json()
    assert "Chia Seeds" in {r["name"] for r in all_rows}

    history = client.post("/admin/costing/ingredients/oats", headers=auth(),
                          json={"cost_per_kg": 250, "supplier": "Wakulima Market"}).json()
    assert [h["cost_per_kg"] for h in history] == [250, 200]
    oats = next(r for r in client.get("/admin/costing/ingredients", headers=auth()).json() if r["name"] == "Oats")
    assert (oats["cost_per_kg"], oats["supplier"], oats["price_changes"]) == (250, "Wakulima Market", 2)
    assert client.delete(f"/admin/costing/prices/{history[0]['id']}", headers=auth()).status_code == 204
    assert len(client.get("/admin/costing/ingredients/oats/history", headers=auth()).json()) == 1


def test_cost_items_and_settings(client):
    assert len(client.get("/admin/costing/items", headers=auth()).json()) == 4
    bad = client.post("/admin/costing/items", headers=auth(),
                      json={"name": "Fee", "amount": 150, "basis": "percent_of_price"})
    assert bad.status_code == 422
    made = client.post("/admin/costing/items", headers=auth(), json={"name": "Sachets", "amount": 12, "basis": "per_kit"})
    item_id = made.json()["id"]
    updated = client.put(f"/admin/costing/items/{item_id}", headers=auth(),
                         json={"name": "Sachets", "amount": 15, "basis": "per_kit", "is_active": False}).json()
    assert (updated["amount"], updated["is_active"]) == (15, False)
    assert client.delete(f"/admin/costing/items/{item_id}", headers=auth()).status_code == 204
    assert client.get("/admin/costing/settings", headers=auth()).json() == {"target_margin_percent": 40.0}
    assert client.put("/admin/costing/settings", headers=auth(), json={"target_margin_percent": 100}).status_code == 422
