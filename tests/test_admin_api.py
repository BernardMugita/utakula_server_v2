from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from models.athlete_profile_model import AthleteProfileModel
from models.calorie_model import CalorieModel
from models.food_feedback_model import FoodFeedbackModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.membership_model import MembershipModel
from models.models import Base
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from routes import admin_routes
from utils.enums import BillingCycle, MembershipType, PaymentMethod, SubscriptionStatus
from utils.jwt_utils import create_access_token

ADMIN = {"user_id": "u-admin", "username": "boss", "role": "admin"}
USER = {"user_id": "u-ann", "username": "ann", "role": "user"}


def auth(claims):
    return {"Authorization": f"Bearer {create_access_token(claims)}"}


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id="u-admin", username="boss", email="boss@x.ke", role="admin", device_token="t1"),
        UserModel(id="u-ann", username="ann", email="ann@x.ke", device_token="t2"),
        UserModel(id="u-ben", username="ben", email="ben@x.ke", google_oauth_id="g-ben"),
    ])
    rice = FoodModel(id="f-rice", name="Rice", macro_nutrient="Carbohydrate",
                     meal_type=MealTypeEnum.SUPPER_OR_LUNCH, role="staple")
    rice.calories = CalorieModel(total=130, breakdown={"carbohydrate": {"amount": 28, "calories": 112, "unit": "g"}})
    beans = FoodModel(id="f-beans", name="Beans", macro_nutrient="Protein",
                      meal_type=MealTypeEnum.SUPPER_OR_LUNCH, role="protein")
    beans.calories = CalorieModel(total=120, breakdown={})
    onion = FoodModel(id="f-onion", name="Onion", macro_nutrient="Fiber",
                      meal_type=MealTypeEnum.SIDE_DISH, is_plannable=False)
    onion.calories = CalorieModel(total=40, breakdown={})
    session.add_all([rice, beans, onion])
    session.add(MealPlanModel(id="p1", user_id="u-ann", members=[], meal_plan={}))
    session.add(MealPlanDayModel(id="d1", meal_plan_id="p1", day="Monday", total_calories=1800))
    session.add(MealPlanMealModel(id="m1", day_plan_id="d1", meal_type="lunch"))
    session.add(MealPlanFoodItemModel(meal_id="m1", food_id="f-rice", grams=200, servings=1))
    session.add_all([
        FoodFeedbackModel(user_id="u-ann", food_id="f-beans", signal="disliked"),
        FoodFeedbackModel(user_id="u-ann", food_id="f-beans", signal="swapped"),
        FoodFeedbackModel(user_id="u-ann", food_id="f-rice", signal="kept"),
    ])
    session.add(UserMetricsModel(user_id="u-ann", gender="female", age=30, weight_kg=60, height_cm=165, body_fat_percentage=25,
                                 activity_level="sedentary", calculated_tdee=1900))
    session.add(MembershipModel(id="ms1", membership_type=MembershipType.PLUS, membership_name="Plus",
                                membership_price=300, billing_cycle=BillingCycle.MONTHLY, features={}))
    session.add(SubscriptionModel(user_id="u-ann", membership_id="ms1",
                                  subscription_status=SubscriptionStatus.ACTIVE,
                                  payment_method=PaymentMethod.MPESA, amount_paid=300, currency="KES",
                                  subscription_start_date=datetime(2026, 11, 1),
                                  subscription_end_date=datetime(2026, 12, 1)))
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


# ── access ──

def test_every_route_requires_a_token(client):
    assert client.get("/admin/foods").status_code == 401


def test_non_admins_are_refused(client):
    assert client.get("/admin/foods", headers=auth(USER)).status_code == 403
    assert client.get("/admin/users/stats", headers=auth(USER)).status_code == 403


def test_me_identifies_the_admin(client):
    body = client.get("/admin/me", headers=auth(ADMIN)).json()
    assert body == {"user_id": "u-admin", "username": "boss", "role": "admin"}


# ── foods ──

def test_list_includes_usage_and_feedback(client):
    foods = {f["name"]: f for f in client.get("/admin/foods", headers=auth(ADMIN)).json()}
    assert list(foods) == ["Beans", "Onion", "Rice"]
    assert foods["Rice"]["times_planned"] == 1
    assert foods["Rice"]["calories"]["total"] == 130
    assert foods["Beans"]["feedback"] == {"kept": 0, "removed": 0, "swapped": 1, "disliked": 1}
    assert foods["Onion"]["is_plannable"] is False


def test_create_food_with_every_field(client):
    response = client.post("/admin/foods", headers=auth(ADMIN), json={
        "name": " Githeri ", "swahili_name": "Githeri", "macro_nutrient": "Carbohydrate",
        "meal_type": "lunch or supper", "role": "staple", "reference_portion_grams": 150,
        "allergens": [], "dietary_tags": ["vegan", "vegan"], "suitable_for_conditions": ["diabetes"],
        "calories": {"total": 210, "breakdown": {"protein": {"amount": 8, "calories": 32}}},
    })
    assert response.status_code == 201
    food = response.json()
    assert food["name"] == "Githeri"
    assert food["dietary_tags"] == ["vegan"]
    assert food["calories"]["breakdown"]["protein"]["unit"] == "g"


def test_create_rejects_duplicates_and_unknown_values(client):
    base = {"macro_nutrient": "Protein", "meal_type": "lunch or supper", "calories": {"total": 1}}
    assert client.post("/admin/foods", headers=auth(ADMIN), json={**base, "name": "rice"}).status_code == 409
    assert client.post("/admin/foods", headers=auth(ADMIN),
                       json={**base, "name": "X", "role": "dessert"}).status_code == 422
    assert client.post("/admin/foods", headers=auth(ADMIN),
                       json={**base, "name": "Y", "allergens": ["glitter"]}).status_code == 422


def test_patch_changes_only_what_is_sent(client):
    response = client.patch("/admin/foods/f-rice", headers=auth(ADMIN),
                            json={"swahili_name": "Wali", "is_perishable": True,
                                  "calories": {"total": 140, "breakdown": {}}})
    assert response.status_code == 200
    food = response.json()
    assert (food["swahili_name"], food["is_perishable"], food["role"]) == ("Wali", True, "staple")
    assert food["calories"]["total"] == 140


def test_patch_cannot_blank_a_required_field(client):
    assert client.patch("/admin/foods/f-rice", headers=auth(ADMIN), json={"name": None}).status_code == 422


def test_set_ingredients_and_read_them_back(client):
    response = client.put("/admin/foods/f-beans/ingredients", headers=auth(ADMIN), json={
        "ingredients": [{"ingredient_id": "f-onion", "grams_per_reference": 15, "optional": True}],
    })
    assert response.status_code == 200
    assert response.json()["ingredients"] == [
        {"ingredient_id": "f-onion", "grams_per_reference": 15.0, "optional": True, "name": "Onion"},
    ]
    onion = client.get("/admin/foods/f-onion", headers=auth(ADMIN)).json()
    assert onion["used_in"] == [{"id": "f-beans", "name": "Beans"}]


def test_ingredients_cannot_form_a_cycle(client, db):
    db.add(FoodIngredientModel(food_id="f-beans", ingredient_id="f-onion", grams_per_reference=10))
    db.commit()
    response = client.put("/admin/foods/f-onion/ingredients", headers=auth(ADMIN), json={
        "ingredients": [{"ingredient_id": "f-beans", "grams_per_reference": 5}],
    })
    assert response.status_code == 422
    assert client.put("/admin/foods/f-onion/ingredients", headers=auth(ADMIN), json={
        "ingredients": [{"ingredient_id": "f-onion", "grams_per_reference": 5}],
    }).status_code == 422


def test_delete_refuses_a_food_in_use(client):
    response = client.delete("/admin/foods/f-rice", headers=auth(ADMIN))
    assert response.status_code == 409
    assert "1 planned meals" in response.json()["detail"]


def test_delete_an_unused_food(client, db):
    assert client.delete("/admin/foods/f-beans", headers=auth(ADMIN)).status_code == 204
    assert db.get(FoodModel, "f-beans") is None
    assert client.get("/admin/foods/f-beans", headers=auth(ADMIN)).status_code == 404


# ── users ──

def test_user_list_and_search(client):
    rows = client.get("/admin/users", headers=auth(ADMIN)).json()
    assert [r["username"] for r in rows] == ["ann", "ben", "boss"]
    ann = rows[0]
    assert (ann["has_meal_plan"], ann["has_metrics"], ann["subscription_status"],
            ann["membership_name"]) == (True, True, "active", "Plus")
    found = client.get("/admin/users", params={"search": "BEN@"}, headers=auth(ADMIN)).json()
    assert [r["username"] for r in found] == ["ben"]


def test_user_detail(client):
    ann = client.get("/admin/users/u-ann", headers=auth(ADMIN)).json()
    assert ann["meal_plan"] == {"id": "p1", "type": "PERSONAL", "source": "LIBRARY", "days": 1,
                                "meals": 1, "average_daily_kcal": 1800, "sharing_paused": False}
    assert ann["feedback"]["disliked"] == 1
    assert ann["subscription"]["membership"] == "Plus"


def test_body_metrics_are_private_to_the_user(client, db):
    """Admins may see that metrics exist, never what they are."""
    private = {"metrics", "gender", "age", "weight_kg", "height_cm", "body_fat_percentage",
               "activity_level", "tdee", "calculated_tdee", "body_goal"}

    def keys(value):
        if isinstance(value, dict):
            return set(value).union(*map(keys, value.values()))
        if isinstance(value, list):
            return set().union(*map(keys, value))
        return set()

    db.add(AthleteProfileModel(user_id="u-ann", training_focus="strength", sessions_per_week=3,
                               body_goal="WEIGHT_LOSS"))
    db.commit()
    detail = client.get("/admin/users/u-ann", headers=auth(ADMIN)).json()
    assert detail["has_metrics"] is True and detail["athlete"]["sessions_per_week"] == 3
    assert not keys(detail) & private
    assert not keys(client.get("/admin/users", headers=auth(ADMIN)).json()) & private


def test_role_changes_but_not_your_own_demotion(client):
    response = client.patch("/admin/users/u-ben/role", headers=auth(ADMIN), json={"role": "admin"})
    assert response.json()["role"] == "admin"
    assert client.patch("/admin/users/u-admin/role", headers=auth(ADMIN),
                        json={"role": "user"}).status_code == 409


def test_stats(client):
    stats = client.get("/admin/users/stats", headers=auth(ADMIN)).json()
    assert (stats["total_users"], stats["admins"], stats["with_device"]) == (3, 1, 2)
    assert (stats["with_meal_plan"], stats["meals_planned"], stats["with_metrics"]) == (1, 1, 1)
    assert {i["label"]: i["count"] for i in stats["subscriptions"]} == {"active": 1, "no subscription": 2}
    assert {i["label"]: i["count"] for i in stats["login_types"]} == {"password": 2, "google_oauth": 1}
    assert stats["average_tdee"] == 1900
    assert stats["most_planned"] == [{"food_id": "f-rice", "name": "Rice", "count": 1}]
    assert stats["most_rejected"] == [{"food_id": "f-beans", "name": "Beans", "count": 2}]
