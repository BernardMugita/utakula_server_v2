"""The dashboard's meals and pantry: the week the user follows, and their stock.

Reuses the account tests' in-memory database and plans.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.account_controller import AccountController
from controllers.helpers.blend_delivery import to_local
from models.alert_model import AlertModel
from models.athlete_profile_model import AthleteProfileModel
from models.calorie_model import CalorieModel
from models.food_model import FoodModel, MealTypeEnum
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.membership_model import MembershipModel
from models.models import Base
from models.pantry_item_model import PantryItemModel
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from tests.test_account import OTHER, USER, metrics, plans, subscribe  # noqa: F401  fixtures
from utils.enums import ShareStatus, SubscriptionStatus

account = AccountController()
TODAY = to_local(datetime.utcnow()).strftime("%A")


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        FoodModel.__table__, CalorieModel.__table__, UserMetricsModel.__table__,
        AthleteProfileModel.__table__, PantryItemModel.__table__, AlertModel.__table__,
        HouseholdModel.__table__, HouseholdMemberModel.__table__,
        MealPlanModel.__table__, MealPlanDayModel.__table__, MealPlanMealModel.__table__,
        MealPlanFoodItemModel.__table__, MealPlanShareModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id=USER["user_id"], username="ann", email="ann@x.ke"),
        UserModel(id=OTHER["user_id"], username="ben", email="ben@x.ke"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


def food(db, name, kcal_per_100):
    f = FoodModel(name=name, macro_nutrient="Carbohydrate", meal_type=MealTypeEnum.BREAKFAST,
                  reference_portion_grams=100, allergens=[])
    db.add(f)
    db.flush()
    db.add(CalorieModel(food_id=f.id, total=kcal_per_100, breakdown={
        "protein": {"amount": 10, "calories": 40, "unit": "g"},
        "carbohydrate": {"amount": 20, "calories": 80, "unit": "g"},
        "fat": {"amount": 5, "calories": 45, "unit": "g"},
        "fiber": {"amount": 2, "calories": 4, "unit": "g"},
    }))
    return f


def plan_for(db, owner, items, **extra):
    """``items``: {day: {meal: [(food, grams, member_portions)]}}."""
    plan = MealPlanModel(user_id=owner["user_id"], members=[], meal_plan={}, **extra)
    db.add(plan)
    db.flush()
    for day_name, meals in items.items():
        day = MealPlanDayModel(meal_plan_id=plan.id, day=day_name, total_calories=0)
        db.add(day)
        db.flush()
        total = 0
        for meal_type, foods in meals.items():
            meal = MealPlanMealModel(day_plan_id=day.id, meal_type=meal_type)
            db.add(meal)
            db.flush()
            for f, grams, portions in foods:
                db.add(MealPlanFoodItemModel(meal_id=meal.id, food_id=f.id, grams=grams,
                                             servings=1, member_portions=portions))
                total += db.get(CalorieModel, f.calories.id).total * grams / 100 if f.calories else 0
        day.total_calories = total
    db.commit()
    return plan


# ── Meals ──

def test_no_plan(db):
    view = account.meals(db, USER)
    assert view.has_plan is False and view.days == [] and view.today == TODAY


def test_own_plan_marks_today_and_totals(db):
    oats, rice = food(db, "Oats", 380), food(db, "Rice", 130)
    metrics(db)  # 2400 TDEE, no athlete goal → maintenance
    plan_for(db, USER, {
        TODAY: {"breakfast": [(oats, 80, None)], "lunch": [(rice, 200, None)]},
        "Sunday" if TODAY != "Sunday" else "Monday": {"supper": [(rice, 150, None)]},
    })
    view = account.meals(db, USER)
    assert view.has_plan and view.shared_from is None and view.daily_target == 2400
    today = next(d for d in view.days if d.is_today)
    assert [f.name for f in today.meals["breakfast"]] == ["Oats"]
    assert today.meals["breakfast"][0].kcal == 304
    assert today.kcal == 304 + 260
    assert today.meals["supper"] == []
    assert sum(d.is_today for d in view.days) == 1


def test_shared_plan_reads_as_a_member(db, plans):
    rice = food(db, "Rice", 130)
    subscribe(db, plans.plus, user=OTHER)  # the owner pays for sharing
    plan = plan_for(db, OTHER, {TODAY: {"lunch": [(rice, 200, None)]}})
    db.add(MealPlanShareModel(meal_plan_id=plan.id, user_id=USER["user_id"], invited_by=OTHER["user_id"],
                              status=ShareStatus.ACCEPTED.value))
    db.get(UserModel, USER["user_id"]).active_meal_plan_id = plan.id
    db.commit()

    view = account.meals(db, USER)
    assert view.shared_from == "ben" and not view.paused
    assert view.days[0].meals["lunch"][0].name == "Rice"


def test_family_plan_shows_my_portion_and_swaps(db):
    rice, fish, beef = food(db, "Rice", 130), food(db, "Fish", 120), food(db, "Beef", 250)
    house = HouseholdModel(owner_id=USER["user_id"], name="Home")
    db.add(house)
    db.flush()
    me = HouseholdMemberModel(household_id=house.id, linked_user_id=USER["user_id"], display_name="Ann")
    kid = HouseholdMemberModel(household_id=house.id, display_name="Kid")
    db.add_all([me, kid])
    db.flush()
    plan_for(db, USER, {TODAY: {"lunch": [
        (rice, 200, [{"member_id": me.id, "name": "Ann", "grams": 150, "calories": 195},
                     {"member_id": kid.id, "name": "Kid", "grams": 100, "calories": 130}]),
        (beef, 100, [{"member_id": me.id, "name": "Ann", "grams": 100, "calories": 250,
                      "swap": {"food_id": fish.id, "name": "Fish", "image_url": None, "grams": 210}}]),
    ]}}, plan_type="FAMILY", household_id=house.id)

    today = account.meals(db, USER).days[0]
    rice_line, swap = today.meals["lunch"]
    assert (rice_line.grams, rice_line.kcal) == (150, 195)
    assert (swap.name, swap.grams, swap.instead_of) == ("Fish", 210, "Beef")
    assert today.kcal == 445


# ── Pantry ──

def stock(db, holder, f, grams, days=None):
    db.add(PantryItemModel(user_id=holder["user_id"], food_id=f.id, quantity_grams=grams, unit="g",
                           expires_at=datetime.utcnow() + timedelta(days=days, hours=1) if days is not None else None))
    db.commit()


def test_pantry_is_locked_on_free(db, plans):
    stock(db, USER, food(db, "Milk", 60), 500, days=2)
    view = account.pantry(db, USER)
    assert view.access == "none" and view.required_tier == "plus" and view.items == []


def test_pantry_sorted_by_expiry_with_counts(db, plans):
    subscribe(db, plans.plus)
    milk, rice, salt, eggs = food(db, "Milk", 60), food(db, "Rice", 130), food(db, "Salt", 0), food(db, "Eggs", 150)
    stock(db, USER, rice, 2000, days=90)
    stock(db, USER, salt, 500)
    stock(db, USER, milk, 1000, days=1)
    stock(db, USER, eggs, 300, days=-2)
    stock(db, USER, food(db, "Used up", 10), 0, days=1)  # nothing left: not shown

    view = account.pantry(db, USER)
    assert view.access == "full"
    assert [i.food_name for i in view.items] == ["Eggs", "Milk", "Rice", "Salt"]
    assert [i.days_left for i in view.items] == [-2, 1, 90, None]
    assert (view.expired, view.expiring_soon, view.total) == (1, 1, 4)


def test_lapsed_plan_is_read_only(db, plans):
    subscribe(db, plans.plus, days=-1, status=SubscriptionStatus.EXPIRED)
    stock(db, USER, food(db, "Milk", 60), 500, days=2)
    view = account.pantry(db, USER)
    # Their stock is kept and shown; the app won't let them change it.
    assert view.access == "read_only" and view.total == 1


def test_shared_pantry_follows_the_owners_plan(db, plans):
    subscribe(db, plans.plus, user=OTHER)
    plan = plan_for(db, OTHER, {})
    db.add(MealPlanShareModel(meal_plan_id=plan.id, user_id=USER["user_id"], invited_by=OTHER["user_id"],
                              status=ShareStatus.ACCEPTED.value))
    db.get(UserModel, USER["user_id"]).active_meal_plan_id = plan.id
    db.commit()
    stock(db, OTHER, food(db, "Owner's rice", 130), 1000, days=10)
    stock(db, USER, food(db, "My own milk", 60), 500, days=1)

    view = account.pantry(db, USER)  # the member has no plan of their own
    assert view.access == "full" and view.shared_from == "ben"
    assert [i.food_name for i in view.items] == ["Owner's rice"]
