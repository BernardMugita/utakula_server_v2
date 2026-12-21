"""Saving what you cannot eat: open to everyone, and respected everywhere."""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from controllers.athlete_controller import AthleteController
from controllers.helpers.chat_tools import ToolContext, run_tool
from controllers.helpers.dietary_needs import FIELDS, save_needs, saved_needs
from controllers.household_controller import HouseholdController, member_allergies
from controllers.new_meal_plan_controller import MealPlanController
from models.athlete_profile_model import AthleteProfileModel
from models.dietary_profile_model import DietaryProfileModel
from models.food_model import FoodModel
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.user_model import UserModel
from routes import account_routes
from schemas.athlete_schema import AthleteProfileSaveRequest
from schemas.meal_plan_schema import MealPlanPreferences
from scripts import eval_chat
from utils.auth_dependency import get_current_user
from utils.jwt_utils import create_access_token

ME = {"user_id": eval_chat.USER["user_id"], "role": "user"}  # no subscription


@pytest.fixture
def db():
    """The catalogue and one free user with body metrics."""
    session = eval_chat.new_database()
    yield session
    session.close()


@pytest.fixture
def api(db):
    app = FastAPI()
    app.include_router(account_routes.router)
    app.dependency_overrides[account_routes.get_db_connection] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: ME
    return TestClient(app)


def saved(db):
    needs = saved_needs(db, ME["user_id"])
    return {name: getattr(needs, name) for name in FIELDS}


def save(db, **lists):
    save_needs(db, ME["user_id"], **lists)
    db.commit()


# ── The endpoint ─────────────────────────────────────────────────────────────


def test_someone_without_a_subscription_can_save_and_clear_allergies(api, db):
    nothing = {"allergies": [], "dietary_restrictions": [], "medical_conditions": []}
    assert api.get("/account/dietary-needs").json() == nothing

    answer = api.put("/account/dietary-needs", json={"allergies": ["peanuts", "dairy"], "medical_conditions": ["diabetes"]})
    assert answer.status_code == 200
    assert answer.json() == {**nothing, "allergies": ["dairy", "peanuts"], "medical_conditions": ["diabetes"]}

    # What is left out is not touched; an empty list clears.
    assert api.put("/account/dietary-needs", json={"allergies": []}).json() == {
        **nothing, "medical_conditions": ["diabetes"]}
    assert db.query(AthleteProfileModel).count() == 0


@pytest.mark.parametrize("body", [{}, {"allergies": ["nuts"]}, {"allergies": None}])
def test_what_would_protect_nobody_is_refused(api, db, body):
    assert api.put("/account/dietary-needs", json=body).status_code == 422
    assert db.query(DietaryProfileModel).count() == 0


# ── The planner in the app ───────────────────────────────────────────────────


def planned(db, **preferences):
    answer = asyncio.run(MealPlanController().suggest_meal_plan(
        MealPlanPreferences(body_goal="MAINTENANCE", **preferences), db, f"Bearer {create_access_token(ME)}"))
    dishes = {dish.id for day in answer["payload"]["meal_plan"]
              for meal in day["meal_plan"].values() for dish in meal}
    return db.query(FoodModel).filter(FoodModel.id.in_(dishes)).all()


@pytest.mark.parametrize("sent", [{}, {"allergies": []}, {"allergies": ["eggs"]}])
def test_the_planner_never_serves_a_saved_allergy(db, sent):
    assert any("dairy" in food.allergens for food in planned(db))
    save(db, allergies=["dairy"])
    avoid = {"dairy", *sent.get("allergies", [])}
    assert not any(avoid & set(food.allergens) for food in planned(db, **sent))


def test_a_saved_diet_stands_in_only_when_none_is_sent(db):
    save(db, dietary_restrictions=["vegetarian"])
    assert all("vegetarian" in food.dietary_tags for food in planned(db))
    assert not all("vegetarian" in food.dietary_tags for food in planned(db, dietary_restrictions=[]))


# ── Athlete-0 ────────────────────────────────────────────────────────────────


def athlete(db, **fields):
    answer = AthleteController().save_profile(
        db, AthleteProfileSaveRequest(training_focus="strength", **fields), ME)
    assert answer["status"] == "success"
    return answer["payload"]


def test_setting_up_athlete_zero_does_not_wipe_a_saved_allergy(db):
    """Its form starts empty for a new athlete, and sends empty lists."""
    save(db, allergies=["dairy"])
    shown = athlete(db, allergies=[], medical_conditions=["gout"], dietary_restrictions=[])
    assert (shown["allergies"], shown["medical_conditions"]) == (["dairy"], ["gout"])

    # From then on the form shows what is saved, so clearing it is meant.
    assert AthleteController().get_profile(db, ME)["payload"]["allergies"] == ["dairy"]
    assert athlete(db, allergies=[])["allergies"] == []
    assert saved(db)["medical_conditions"] == ["gout"]  # not sent, not touched


def test_blends_use_what_was_saved_outside_athlete_zero(db):
    save(db, allergies=["dairy"], medical_conditions=["gout"])
    inputs = AthleteController()._gather_inputs(db, ME["user_id"])
    assert (inputs.allergies, inputs.medical_conditions) == (["dairy"], ["gout"])


# ── Family plans ─────────────────────────────────────────────────────────────


def test_a_family_plan_avoids_what_a_member_saved_without_saying_so(db):
    owner = ME["user_id"]
    db.add(UserModel(id="partner", username="ben", email="ben@x.ke"))
    db.flush()
    household = HouseholdModel(owner_id=owner, name="Home")
    household.members = [
        HouseholdMemberModel(linked_user_id=owner, display_name="Me", allergies=["eggs"]),
        HouseholdMemberModel(linked_user_id="partner", display_name="Ben", tdee=2200),
    ]
    db.add(household)
    save_needs(db, "partner", allergies=["dairy"])
    db.commit()
    controller = HouseholdController()

    answer = asyncio.run(controller.suggest_plan(db, ME, MealPlanController.plannable_foods))
    assert answer.status == "success", answer.message
    days = answer.payload.model_dump()["meal_plan"]
    dishes = {dish["id"] for day in days for meal in day["meal_plan"].values() for dish in meal}
    foods = db.query(FoodModel).filter(FoodModel.id.in_(dishes)).all()
    assert foods and not any({"dairy", "eggs"} & set(food.allergens) for food in foods)

    ben = household.members[1] if household.members[1].display_name == "Ben" else household.members[0]
    assert member_allergies(db, ben) == ["dairy"]
    assert "dairy" not in controller.get(db, ME).model_dump_json()


# ── The assistant ────────────────────────────────────────────────────────────


@pytest.fixture
def tool(db):
    ctx = ToolContext(db=db, current_user=ME, authorization=f"Bearer {create_access_token(ME)}")
    return lambda **lists: asyncio.run(run_tool("save_dietary_needs", lists, ctx))


def test_an_allergy_told_to_the_assistant_is_remembered(db, tool):
    save(db, allergies=["dairy"])
    told = tool(allergies=["fish", "dairy"], dietary_restrictions=[], medical_conditions=[])
    assert told.ok and told.summary == "Saved to your dietary needs: fish"
    assert saved(db)["allergies"] == ["dairy", "fish"]
    assert tool(allergies=["fish"]).summary == "Already in your dietary needs"


def test_the_assistant_cannot_remove_or_invent_one(db, tool):
    save(db, allergies=["dairy"])
    tool(allergies=[], dietary_restrictions=[], medical_conditions=[])
    assert tool(allergies=["pineapple"]).ok is False
    assert saved(db)["allergies"] == ["dairy"]


# ── Privacy ──────────────────────────────────────────────────────────────────


def test_admins_are_not_shown_it(db):
    from controllers.admin_user_controller import AdminUserController

    save(db, allergies=["shellfish"], medical_conditions=["kidney_disease"])
    detail = AdminUserController().get_user(db, ME["user_id"]).model_dump_json()
    assert "shellfish" not in detail and "kidney_disease" not in detail
