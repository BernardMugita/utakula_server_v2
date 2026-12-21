"""Elite family plans: who is fed, how much, and their share of each meal."""

import asyncio
import json
import types
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers import household_controller as households
from controllers.helpers import family_energy, push
from controllers.helpers.family_energy import TargetUnavailable, daily_target, with_portions
from controllers.helpers.family_reminders import own_portions
from controllers.helpers.meal_plan_helpers import MealPlanHelpers
from controllers.household_controller import HouseholdController
from controllers.new_meal_plan_controller import MealPlanController
from models.dietary_profile_model import DietaryProfileModel
from models.alert_model import AlertModel
from models.calorie_model import CalorieModel
from models.food_feedback_model import FoodFeedbackModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.membership_model import MembershipModel
from models.models import Base
from models.notification_model import NotificationModel
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from schemas.household_schema import HouseholdSave, MemberAdd, MemberRef, MemberUpdate
from schemas.meal_plan_schema import MealPlanCreate, MealPlanUpdate
from utils.enums import BillingCycle, MembershipType, SubscriptionStatus
from utils.jwt_utils import create_access_token

OWNER = {"user_id": "u-owner", "role": "user"}
PARTNER = "u-partner"


# ---------------------------------------------------------------------------
# How much each person needs
# ---------------------------------------------------------------------------


def test_a_child_reads_off_the_guidelines_table():
    target = daily_target(age=8, sex="female", weight_kg=None, height_cm=None,
                          activity_level="moderately_active")
    assert (target.kcal, target.source) == (1600, "table")


def test_a_child_is_never_given_a_deficit_or_the_adult_floor():
    toddler = daily_target(age=2, sex="male", weight_kg=None, height_cm=None, body_goal="WEIGHT_LOSS")
    assert toddler.kcal == 1000


def test_children_under_two_are_not_planned_for():
    with pytest.raises(TargetUnavailable):
        daily_target(age=1, sex="male", weight_kg=None, height_cm=None)


def test_an_adult_uses_mifflin_st_jeor_and_their_goal():
    # 10*70 + 6.25*175 - 5*30 + 5 = 1648.75; x1.55 = 2555.6; -500 for loss.
    target = daily_target(age=30, sex="male", weight_kg=70, height_cm=175,
                          activity_level="moderately_active", body_goal="WEIGHT_LOSS")
    assert (target.kcal, target.source) == (2056, "formula")


def test_an_adult_is_kept_inside_the_safe_range():
    small = daily_target(age=80, sex="female", weight_kg=40, height_cm=145, body_goal="WEIGHT_LOSS")
    assert small.kcal == family_energy.ADULT_FLOOR


def test_an_adult_without_measurements_needs_a_figure():
    with pytest.raises(TargetUnavailable):
        daily_target(age=40, sex="female", weight_kg=None, height_cm=None)


def test_an_entered_figure_and_a_profile_win_in_that_order():
    entered = daily_target(age=40, sex="female", weight_kg=None, height_cm=None,
                           tdee=2100, profile_tdee=2500)
    profile = daily_target(age=40, sex="female", weight_kg=None, height_cm=None, profile_tdee=2500)
    assert (entered.kcal, entered.source) == (2100, "entered")
    assert (profile.kcal, profile.source) == (2500, "profile")


def week(grams=200.0, kcal=300.0):
    food = {"id": "f-ugali", "name": "Ugali", "image_url": "", "grams": grams, "servings": 1,
            "calories_per_100g": 150, "total_calories": kcal}
    return [{"day": "Monday", "meal_plan": {"breakfast": [], "lunch": [food], "supper": []},
             "total_calories": kcal}]


def test_each_person_gets_the_menu_scaled_to_their_target():
    [day] = with_portions(week(), [("m1", "Me", 2000), ("m2", "Kid", 1000)], reference=2000)
    [food] = day["meal_plan"]["lunch"]

    assert food["grams"] == 200  # the plan's own amount is untouched
    assert [(p["name"], p["grams"], p["calories"]) for p in food["member_portions"]] == [
        ("Me", 200, 300.0), ("Kid", 100, 150.0),
    ]


def test_portions_round_to_five_grams_and_never_to_nothing():
    assert family_energy.portion(203, 1.0) == 205
    assert family_energy.portion(4, 0.2) == 5
    assert family_energy.portion(0, 1.0) == 0


# ---------------------------------------------------------------------------
# The household
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        DietaryProfileModel.__table__,
        UserModel.__table__, UserMetricsModel.__table__, MembershipModel.__table__,
        SubscriptionModel.__table__, MealPlanModel.__table__, MealPlanDayModel.__table__,
        MealPlanMealModel.__table__, MealPlanFoodItemModel.__table__, FoodFeedbackModel.__table__,
        MealPlanShareModel.__table__, AlertModel.__table__, NotificationModel.__table__,
        HouseholdModel.__table__, HouseholdMemberModel.__table__,
        FoodModel.__table__, CalorieModel.__table__, FoodIngredientModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add(UserModel(id=OWNER["user_id"], username="owner", email="owner@x.ke"))
    session.add(UserModel(id=PARTNER, username="partner", email="partner@x.ke"))
    session.add(UserModel(id="u-stranger", username="stranger", email="s@x.ke"))
    for uid, tdee in ((OWNER["user_id"], 2400), (PARTNER, 2000)):
        session.add(UserMetricsModel(
            user_id=uid, gender="female", age=35, weight_kg=65, height_cm=165,
            body_fat_percentage=25, activity_level="sedentary", calculated_tdee=tdee, is_current=True,
        ))
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(push, "send_push", lambda *a, **k: True)


def elite(db, family=True):
    membership = MembershipModel(
        membership_type=MembershipType.ELITE, membership_name="Elite",
        membership_price=800, billing_cycle=BillingCycle.MONTHLY,
        features={"shared_meal_plans": True, "max_shared_users": 6, "family_meal_plans": family},
    )
    db.add(membership)
    db.flush()
    db.add(SubscriptionModel(
        user_id=OWNER["user_id"], membership_id=membership.id,
        subscription_status=SubscriptionStatus.ACTIVE,
        subscription_end_date=datetime.utcnow() + timedelta(days=20),
    ))
    db.commit()


controller = HouseholdController()


def payload(response):
    if hasattr(response, "body"):
        return response.status_code, json.loads(response.body)
    return 200, response


def kid(**overrides):
    details = dict(display_name="Amani", age=8, sex="female",
                   activity_level="moderately_active", consent=True, allergies=["peanuts"])
    details.update(overrides)
    return MemberAdd(**details)


@pytest.fixture
def household(db):
    elite(db)
    controller.save(db, HouseholdSave(name="The Owners"), OWNER)
    return db.query(HouseholdModel).one()


def test_a_new_household_starts_with_the_owner_in_it(db, household):
    view = controller.get(db, OWNER).payload
    [me] = view.members
    assert (me.display_name, me.is_owner, me.target_kcal, me.target_source) == ("owner", True, 2400, "profile")


def test_a_child_is_added_with_consent_and_gets_a_target(db, household):
    view = controller.add_member(db, kid(), OWNER).payload
    amani = next(m for m in view.members if m.display_name == "Amani")
    assert (amani.target_kcal, amani.target_source, amani.allergies) == (1600, "table", ["peanuts"])
    assert db.query(HouseholdMemberModel).filter_by(display_name="Amani").one().consented_at is not None


def test_no_details_without_consent(db, household):
    code, body = payload(controller.add_member(db, kid(consent=False), OWNER))
    assert code == 400 and "permission" in body["message"]


def test_details_that_cannot_give_a_target_are_refused_up_front(db, household):
    code, body = payload(controller.add_member(
        db, MemberAdd(display_name="Gran", age=70, sex="female", consent=True), OWNER))
    assert code == 400 and "weight" in body["message"]


def test_only_people_on_the_plan_can_be_added_by_account(db, household):
    code, _ = payload(controller.add_member(
        db, MemberAdd(display_name="Stranger", linked_user_id="u-stranger"), OWNER))
    assert code == 400

    plan = MealPlanModel(user_id=OWNER["user_id"], members=[], meal_plan=[])
    db.add(plan)
    db.flush()
    db.add(MealPlanShareModel(meal_plan_id=plan.id, user_id=PARTNER, invited_by=OWNER["user_id"],
                              role="viewer", status="accepted"))
    db.commit()

    view = controller.add_member(db, MemberAdd(display_name="Partner", linked_user_id=PARTNER), OWNER).payload
    partner = next(m for m in view.members if m.has_account and not m.is_owner)
    # Their profile is theirs: the owner sees no metrics and no number.
    assert (partner.age, partner.weight_kg, partner.target_kcal) == (None, None, None)
    assert partner.target_source == "profile"


def test_the_owner_cannot_be_removed_and_others_ids_are_not_found(db, household):
    me = db.query(HouseholdMemberModel).one()
    code, _ = payload(controller.remove_member(db, MemberRef(member_id=me.id), OWNER))
    assert code == 409
    code, _ = payload(controller.remove_member(db, MemberRef(member_id=me.id), {"user_id": "u-stranger"}))
    assert code == 404


def test_a_household_has_room_for_ten(db, household):
    for i in range(households.HOUSEHOLD_MAX_MEMBERS - 1):
        controller.add_member(db, kid(display_name=f"Kid {i}"), OWNER)
    code, _ = payload(controller.add_member(db, kid(display_name="One more"), OWNER))
    assert code == 409


def test_an_update_that_breaks_the_target_is_undone(db, household):
    view = controller.add_member(db, kid(), OWNER).payload
    amani = next(m for m in view.members if m.display_name == "Amani")

    # Grown up, but with nothing to work an adult's needs out from.
    code, body = payload(controller.update_member(
        db, MemberUpdate(member_id=amani.id, age=30), OWNER))

    assert code == 400 and "weight" in body["message"]
    assert db.query(HouseholdMemberModel).filter_by(id=amani.id).one().age == 8


def test_under_twos_are_refused_before_anything_is_stored():
    with pytest.raises(ValueError):
        MemberUpdate(member_id="m", age=1)


def test_the_routes_are_elite(monkeypatch):
    import importlib
    import sys

    stub = types.ModuleType("connect")
    stub.SessionLocal = lambda: None
    monkeypatch.setitem(sys.modules, "connect", stub)
    routes = importlib.import_module("routes.household_routes")

    gates = {}
    for route in routes.router.routes:
        [gate] = [d.call for d in route.dependant.dependencies if hasattr(d.call, "feature")]
        gates[route.path.replace("/households", "")] = (gate.feature.value, gate.write)
    assert gates == {
        "/get": ("family_meal_plans", False),
        "/save": ("family_meal_plans", True),
        "/members/add": ("family_meal_plans", True),
        "/members/update": ("family_meal_plans", True),
        "/members/remove": ("family_meal_plans", True),
        "/suggest_plan": ("family_meal_plans", True),
        "/swap_options": ("family_meal_plans", False),
        "/swap": ("family_meal_plans", True),
    }


# ---------------------------------------------------------------------------
# The family week
# ---------------------------------------------------------------------------


def outcome(viable=True):
    return types.SimpleNamespace(is_viable=viable, foods=["f"], explain=lambda: "Peanuts ruled out most.")


@pytest.fixture
def generator(monkeypatch):
    seen = {}

    async def generate(db, foods, target, goal, weight_kg=None, seed_parts=(), standings=None):
        seen.update(target=target, goal=goal, seed=seed_parts)
        return week()

    monkeypatch.setattr(MealPlanHelpers, "generate_user_meal_plan", staticmethod(generate))
    monkeypatch.setattr(households, "standings_for", lambda db, uid: {})
    return seen


def suggest(db, filters=None):
    if filters is not None:
        import controllers.household_controller as module
        module.MealPlanHelpers.filter_with_diagnostics = staticmethod(filters)
    return asyncio.run(controller.suggest_plan(db, OWNER, lambda db: []))


def test_the_week_is_built_for_the_owner_and_shared_by_everyone(db, household, generator, monkeypatch):
    controller.add_member(db, kid(), OWNER)
    calls = []
    monkeypatch.setattr(MealPlanHelpers, "filter_with_diagnostics",
                        staticmethod(lambda d, a, m, foods: calls.append(a) or outcome()))

    suggestion = asyncio.run(controller.suggest_plan(db, OWNER, lambda db: [])).payload

    # Everyone's allergies, once, for the shared menu.
    assert calls[0] == ["peanuts"]
    assert generator["target"] == suggestion.family_reference_kcal == 2400
    food = suggestion.meal_plan[0].meal_plan.lunch[0]
    food = food if isinstance(food, dict) else food.model_dump()
    assert {(p["name"], p["grams"]) for p in food["member_portions"]} == {("owner", 200), ("Amani", 135)}


def test_a_household_that_rules_out_too_much_names_who(db, household, generator, monkeypatch):
    controller.add_member(db, kid(), OWNER)
    # Amani's own needs are enough to empty the pool.
    monkeypatch.setattr(MealPlanHelpers, "filter_with_diagnostics",
                        staticmethod(lambda d, a, m, foods: outcome(viable="peanuts" not in a)))

    code, body = payload(asyncio.run(controller.suggest_plan(db, OWNER, lambda db: [])))
    assert body["status"] == "warning"
    assert body["message"].startswith("Amani's needs on their own")


def test_nobody_is_planned_for_until_everyone_has_a_target(db, household, generator):
    me = db.query(HouseholdMemberModel).one()
    db.query(UserMetricsModel).filter_by(user_id=OWNER["user_id"]).delete()
    db.commit()

    code, body = payload(asyncio.run(controller.suggest_plan(db, OWNER, lambda db: [])))
    assert body["status"] == "warning" and "profile" in body["message"]


planner = MealPlanController()


def token():
    return f"Bearer {create_access_token(OWNER)}"


def save_family(db, household, grams=200.0):
    body = MealPlanCreate(meal_plan=week(grams), household_id=household.id, family_reference_kcal=2400)
    return planner.create_meal_plan(body, db, token())


def portions_stored(db):
    # Joined through the day: a rewrite deletes the days and leaves the
    # database to cascade, which MySQL does and SQLite without foreign keys
    # does not, so orphans from the previous write are skipped here.
    [item] = (
        db.query(MealPlanFoodItemModel)
        .join(MealPlanMealModel, MealPlanMealModel.id == MealPlanFoodItemModel.meal_id)
        .join(MealPlanDayModel, MealPlanDayModel.id == MealPlanMealModel.day_plan_id)
        .all()
    )
    return {(p["name"], p["grams"]) for p in item.member_portions}


def test_saving_makes_a_family_plan_with_portions_worked_out_here(db, household):
    controller.add_member(db, kid(), OWNER)
    response = save_family(db, household)

    assert response["payload"]["plan_type"] == "FAMILY"
    plan = db.query(MealPlanModel).one()
    assert (plan.plan_type, plan.household_id, plan.family_reference_kcal) == ("FAMILY", household.id, 2400)
    assert portions_stored(db) == {("owner", 200), ("Amani", 135)}


def test_only_elite_turns_a_plan_into_a_family_plan(db):
    elite(db, family=False)
    controller.save(db, HouseholdSave(name="H"), OWNER)
    household = db.query(HouseholdModel).one()
    with pytest.raises(HTTPException) as raised:
        save_family(db, household)
    assert raised.value.status_code == 402


def test_someone_elses_household_cannot_be_used(db, household):
    other = HouseholdModel(owner_id="u-stranger", name="Theirs")
    db.add(other)
    db.commit()
    body = MealPlanCreate(meal_plan=week(), household_id=other.id, family_reference_kcal=2400)
    assert planner.create_meal_plan(body, db, token()).status_code == 404


def test_editing_the_plan_reportions_it(db, household):
    controller.add_member(db, kid(), OWNER)
    save_family(db, household)

    planner.update_user_meal_plan(db, MealPlanUpdate(meal_plan=week(grams=400)), token())

    assert portions_stored(db) == {("owner", 400), ("Amani", 265)}


def test_a_change_to_the_household_reportions_the_saved_plan(db, household):
    controller.add_member(db, kid(), OWNER)
    save_family(db, household)
    amani = db.query(HouseholdMemberModel).filter_by(display_name="Amani").one()

    controller.update_member(db, MemberUpdate(member_id=amani.id, activity_level="very_active"), OWNER)
    assert portions_stored(db) == {("owner", 200), ("Amani", 150)}

    controller.remove_member(db, MemberRef(member_id=amani.id), OWNER)
    assert portions_stored(db) == {("owner", 200)}


def test_a_family_plan_can_go_back_to_being_personal(db, household):
    save_family(db, household)
    planner.update_user_meal_plan(db, MealPlanUpdate(meal_plan=week(300), plan_type="PERSONAL"), token())

    plan = db.query(MealPlanModel).one()
    assert (plan.plan_type, plan.household_id) == ("PERSONAL", None)
    assert plan.meal_plan[0]["meal_plan"]["lunch"][0].get("member_portions") is None


def test_a_lapsed_owner_still_edits_their_family_plan(db, household):
    controller.add_member(db, kid(), OWNER)
    save_family(db, household)
    sub = db.query(SubscriptionModel).one()
    sub.subscription_status = SubscriptionStatus.EXPIRED
    sub.subscription_end_date = datetime.utcnow() - timedelta(days=1)
    db.commit()

    response = planner.update_user_meal_plan(db, MealPlanUpdate(meal_plan=week(grams=400)), token())
    assert response["status"] == "success"
    assert portions_stored(db) == {("owner", 400), ("Amani", 265)}


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------


def test_a_reminder_names_the_readers_own_portion(db, household):
    controller.add_member(db, kid(), OWNER)
    save_family(db, household)
    plan = db.query(MealPlanModel).one()
    lunch = plan.meal_plan[0]["meal_plan"]["lunch"]

    [mine] = own_portions(db, plan, OWNER["user_id"], lunch)
    assert mine["name"] == "200 g Ugali"
    # Someone the household does not know gets the plain list.
    assert own_portions(db, plan, "u-stranger", lunch)[0]["name"] == "Ugali"


# ---------------------------------------------------------------------------
# One person eats something else
# ---------------------------------------------------------------------------

from controllers.helpers.family_reminders import own_portions as _own  # noqa: E402
from models.food_model import MealTypeEnum  # noqa: E402
from schemas.household_schema import SwapRequest, SwapTarget  # noqa: E402


def a_food(db, food_id, name, kcal, *, allergens=(), meal_type=MealTypeEnum.SUPPER_OR_LUNCH, role="staple"):
    db.add(FoodModel(
        id=food_id, name=name, macro_nutrient="Carbohydrate", meal_type=meal_type,
        reference_portion_grams=100, role=role, allergens=list(allergens), image_url=f"{name}.png",
    ))
    db.add(CalorieModel(food_id=food_id, total=kcal, breakdown={
        "protein": {"amount": 2, "calories": 8, "unit": "g"},
        "carbohydrate": {"amount": 30, "calories": 120, "unit": "g"},
        "fat": {"amount": 1, "calories": 9, "unit": "g"},
        "fiber": {"amount": 1, "calories": 2, "unit": "g"},
    }))
    db.commit()


UGALI = "00000000-0000-4000-8000-000000000001"
RICE = "00000000-0000-4000-8000-000000000002"
STEW = "00000000-0000-4000-8000-000000000003"
MANGO = "00000000-0000-4000-8000-000000000004"


def ugali_week(day="Monday"):
    days = week()
    days[0]["day"] = day
    days[0]["meal_plan"]["lunch"][0]["id"] = UGALI
    return days


@pytest.fixture
def menu(db, household):
    a_food(db, UGALI, "Ugali", 150)
    a_food(db, RICE, "Rice", 130)
    a_food(db, STEW, "Groundnut stew", 200, allergens=["peanuts"])
    a_food(db, MANGO, "Mango", 60, meal_type=MealTypeEnum.FRUIT, role="fruit")
    controller.add_member(db, kid(), OWNER)
    planner.create_meal_plan(
        MealPlanCreate(meal_plan=ugali_week(), household_id=household.id, family_reference_kcal=2400),
        db, token(),
    )
    return db.query(HouseholdMemberModel).filter_by(display_name="Amani").one()


def target(member, **overrides):
    fields = dict(day="Monday", meal="lunch", food_id=UGALI, member_id=member.id)
    fields.update(overrides)
    return fields


loader = MealPlanController.plannable_foods


def test_swap_options_are_safe_for_them_and_play_the_same_part(db, menu):
    response = controller.swap_options(db, SwapTarget(**target(menu)), OWNER, loader)

    # Not the stew (peanuts), not mango (a fruit), not ugali itself.
    assert [o.name for o in response.payload] == ["Rice"]
    # Their share of ugali is 150 kcal-per-100 g * 135 g ≈ 203 kcal; as rice
    # that is about 155 g, to the nearest 5.
    assert response.payload[0].grams == 155


def test_a_swap_changes_only_their_plate_and_survives_a_resave(db, household, menu):
    response = controller.swap(db, SwapRequest(**target(menu), swap_food_id=RICE), OWNER, loader)
    assert response.status == "success"

    def shares():
        [day] = db.query(MealPlanModel).one().meal_plan
        [food] = day["meal_plan"]["lunch"]
        return {p["name"]: p.get("swap") for p in food["member_portions"]}

    assert shares()["owner"] is None
    assert (shares()["Amani"]["name"], shares()["Amani"]["grams"]) == ("Rice", 155)

    # The household changing re-portions the week; the swap stays.
    controller.update_member(db, MemberUpdate(member_id=menu.id, display_name="Amani", age=9,
                                              sex="female", activity_level="moderately_active",
                                              consent=True, allergies=["peanuts"]), OWNER)
    assert shares()["Amani"]["name"] == "Rice"


def test_putting_them_back_on_the_shared_dish(db, menu):
    controller.swap(db, SwapRequest(**target(menu), swap_food_id=RICE), OWNER, loader)
    controller.swap(db, SwapRequest(**target(menu), swap_food_id=None), OWNER, loader)

    plan = db.query(MealPlanModel).one()
    assert plan.member_swaps == []
    [day] = plan.meal_plan
    assert all("swap" not in p for p in day["meal_plan"]["lunch"][0]["member_portions"])


def test_a_food_they_cannot_eat_is_refused(db, menu):
    response = controller.swap(db, SwapRequest(**target(menu), swap_food_id=STEW), OWNER, loader)
    code, body = payload(response)
    assert code == 409 and "Amani" in body["message"]


def test_a_dish_not_on_the_menu_cannot_be_swapped(db, menu):
    code, _ = payload(controller.swap_options(db, SwapTarget(**target(menu, day="Tuesday")), OWNER, loader))
    assert code == 404


def test_a_swap_goes_when_its_dish_leaves_the_menu(db, household, menu):
    controller.swap(db, SwapRequest(**target(menu), swap_food_id=RICE), OWNER, loader)
    plan = db.query(MealPlanModel).one()

    planner.update_user_meal_plan(db, MealPlanUpdate(meal_plan=ugali_week("Tuesday")), token())

    db.refresh(plan)
    assert plan.member_swaps == []


def test_their_reminder_names_what_they_actually_eat():
    plan = types.SimpleNamespace(plan_type="FAMILY", household_id="h1")
    food = {"name": "Ugali", "member_portions": [
        {"member_id": "m-kid", "grams": 135, "swap": {"name": "Rice", "grams": 155}},
    ]}

    class Query:
        def join(self, *_): return self
        def filter(self, *_): return self
        def first(self): return types.SimpleNamespace(id="m-kid")

    db = types.SimpleNamespace(query=lambda *_: Query())
    assert _own(db, plan, "u-kid", [food])[0]["name"] == "155 g Rice"
