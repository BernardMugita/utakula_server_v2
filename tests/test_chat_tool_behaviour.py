"""The assistant's tools doing their job, down to a real database.

test_chat_tools checks the shape of the tools. These run them through the
controllers with the catalogue we ship, because each bug here once passed every
shape test: the tool was declared correctly and did the wrong thing.
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.helpers import chat_tools, local_time
from controllers.helpers.chat_tools import TOOL_DEFINITIONS, ToolContext, run_tool
from controllers.helpers.feature_access import Access
from models.dietary_profile_model import DietaryProfileModel
from models.calorie_model import CalorieModel
from models.food_feedback_model import FoodFeedbackModel
from models.food_model import FoodModel
from models.models import Base
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from utils.jwt_utils import create_access_token

CATALOGUE = json.loads(
    (Path(__file__).parent.parent / "scripts" / "data" / "foods.json").read_text()
)["foods"]
COLUMNS = (
    "id", "name", "swahili_name", "image_url", "macro_nutrient", "meal_type",
    "reference_portion_grams", "role", "is_plannable", "allergens", "dietary_tags",
    "suitable_for_conditions",
)
MEALS = ("breakfast", "lunch", "supper")


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add(UserModel(id="u1", username="ann", email="ann@x.ke"))
    session.add(UserMetricsModel(
        user_id="u1", gender="female", age=30, weight_kg=75, height_cm=175,
        body_fat_percentage=18, activity_level="moderately_active",
        calculated_tdee=2500, is_current=True,
    ))
    for food in CATALOGUE:
        session.add(FoodModel(**{column: food[column] for column in COLUMNS}))
        session.add(CalorieModel(
            food_id=food["id"], total=food["calories"]["total"],
            breakdown=food["calories"]["breakdown"],
        ))
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def call(db, monkeypatch):
    """Run a tool the way the chat does."""
    monkeypatch.setattr(chat_tools, "access_for", lambda db, user_id, feature: Access.FULL)
    token = create_access_token({"user_id": "u1", "role": "user"})
    ctx = ToolContext(
        db=db, current_user={"user_id": "u1", "role": "user"}, authorization=f"Bearer {token}"
    )
    return lambda name, **arguments: asyncio.run(run_tool(name, arguments, ctx))


def save_profile(db, **needs):
    db.add(DietaryProfileModel(user_id="u1", **needs))
    db.commit()


def suggest(call, **overrides):
    return call("suggest_meal_plan", **{
        "body_goal": "MAINTENANCE", "days": 7, "calorie_target": None,
        "allergies": [], "dietary_restrictions": [], "medical_conditions": [],
        "source": "LIBRARY", **overrides,
    })


def foods_in(db, outcome):
    ids = {
        row["food_id"] for day in outcome.result["days"] for meal in MEALS for row in day[meal]
    }
    assert ids
    return db.query(FoodModel).filter(FoodModel.id.in_(ids)).all()


def food_id(name):
    return next(food["id"] for food in CATALOGUE if food["name"] == name)


# ── 1. Allergies ─────────────────────────────────────────────────────────────


def test_the_test_can_see_dairy(db, call):
    """Without a dairy allergy the plan has dairy, so its absence below means something."""
    assert any("dairy" in food.allergens for food in foods_in(db, suggest(call)))


def test_saved_allergies_and_diet_are_kept_out_of_the_plan(db, call):
    save_profile(db, allergies=["dairy"], dietary_restrictions=["vegetarian"])
    outcome = suggest(call)

    assert outcome.ok, outcome.summary
    for food in foods_in(db, outcome):
        assert "dairy" not in food.allergens, food.name
        assert "vegetarian" in food.dietary_tags, food.name


def test_an_allergy_mentioned_in_chat_counts_without_a_profile(db, call):
    outcome = suggest(call, allergies=["dairy"])
    assert not any("dairy" in food.allergens for food in foods_in(db, outcome))


def test_a_stated_allergy_adds_to_the_saved_ones(db, call):
    save_profile(db, allergies=["dairy"])
    outcome = suggest(call, allergies=["eggs"])

    assert outcome.result["avoided_for"]["allergies"] == ["dairy", "eggs"]
    assert not any({"dairy", "eggs"} & set(food.allergens) for food in foods_in(db, outcome))


def test_no_plan_when_the_saved_needs_cannot_be_read(call, monkeypatch):
    def unreadable(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(chat_tools, "dietary_needs", unreadable)
    outcome = suggest(call)
    assert outcome.ok is False and outcome.meal_plan is None


# ── 2. Days and calories ─────────────────────────────────────────────────────


def test_a_short_plan_starts_today(call, monkeypatch):
    monkeypatch.setattr(local_time, "local_now", lambda: datetime(2026, 12, 25, 18))  # a Friday
    outcome = suggest(call, days=3)

    assert [day["day"] for day in outcome.result["days"]] == ["Friday", "Saturday", "Sunday"]
    # What the app shows is what the model was told.
    assert [day["day"] for day in outcome.meal_plan["meal_plan"]] == ["Friday", "Saturday", "Sunday"]
    assert outcome.summary == "Drew up a 3-day plan"


def test_a_week_keeps_the_planners_order(call):
    days = [day["day"] for day in suggest(call).result["days"]]
    assert days[0] == "Sunday" and len(days) == 7


@pytest.mark.parametrize("days", [0, 8])
def test_days_the_planner_cannot_cover_are_refused(call, days):
    assert suggest(call, days=days).ok is False


def test_the_calorie_target_is_used(call):
    asked = suggest(call, calorie_target=1600.0)
    assert asked.result["target_calories"] == 1600
    for day in asked.result["days"]:
        assert day["total_kcal"] == pytest.approx(1600, rel=0.15)

    assert suggest(call).result["target_calories"] == 2500


def test_an_unsafe_calorie_target_is_refused_in_plain_words(call):
    outcome = suggest(call, calorie_target=800)
    assert outcome.ok is False
    assert outcome.summary.startswith("Daily calorie target should be at least 1200")


def test_the_model_gets_a_plan_it_can_read(call):
    """Foods used to reach it as the text of a Python object."""
    sent = json.dumps(suggest(call).result, default=str)
    assert "MacroBreakdown" not in sent and "image_url" not in sent


# ── 3. Metrics ───────────────────────────────────────────────────────────────


def test_metrics_are_read(call):
    outcome = call("get_user_metrics")
    assert outcome.ok, outcome.summary
    assert outcome.result["calculated_tdee"] == 2500


# ── 4. Feedback ──────────────────────────────────────────────────────────────


def test_a_dislike_is_saved_and_reported_as_saved(db, call):
    outcome = call("record_food_feedback", food_id=food_id("Mandazi"), signal="disliked")
    assert outcome.ok, outcome.summary
    row = db.query(FoodFeedbackModel).one()
    assert (row.food_id, row.signal) == (food_id("Mandazi"), "disliked")


def test_feedback_on_a_food_that_does_not_exist(call):
    outcome = call("record_food_feedback", food_id="nope", signal="disliked")
    assert (outcome.ok, outcome.summary) == (False, "That food does not exist.")


# ── 5. The values offered to the model are ones the tools take ───────────────


def offered(tool, argument):
    definition = next(t["function"] for t in TOOL_DEFINITIONS if t["function"]["name"] == tool)
    return definition["parameters"]["properties"][argument]["enum"]


@pytest.mark.parametrize("goal", offered("suggest_meal_plan", "body_goal"))
def test_every_offered_goal_works(call, goal):
    assert suggest(call, body_goal=goal).ok


@pytest.mark.parametrize("signal", offered("record_food_feedback", "signal"))
def test_every_offered_signal_works(call, signal):
    assert call("record_food_feedback", food_id=food_id("Mandazi"), signal=signal).ok


# ── 6. Finding and adding foods ──────────────────────────────────────────────


@pytest.mark.parametrize("query, expected", [
    ("rice", "Rice (White, Raw)"),
    ("basmati rice", "Rice (White, Raw)"),
    ("unga", "Maize Flour (Unga)"),
    ("dhania", "Coriander (Dhania)"),
    ("SUKUMA WIKI", "Sukuma Wiki (Raw)"),
    ("tomatoes", "Tomato"),
    ("potatoes", "Potatoes (Raw)"),
    ("avocadoes", "Avocado"),
    ("brocoli tomatoe", "Tomato"),
    ("mandzi", "Mandazi"),
])
def test_foods_are_found_by_what_people_call_them(call, query, expected):
    names = [food["food_name"] for food in call("search_foods", queries=[query]).result["matches"][query]]
    assert expected in names


@pytest.mark.parametrize("query", ["quinoa", "fresh", "fresh lobster", "", "Nguvu"])
def test_nothing_is_offered_when_nothing_matches(call, query):
    """Nguvu is a blend: those are prescribed on the Athlete screen only."""
    outcome = call("search_foods", queries=[query])
    assert outcome.ok and outcome.result["matches"][query] == []


def test_bought_food_can_be_added_to_an_empty_pantry(call):
    found = call("search_foods", queries=["rice"]).result["matches"]["rice"]
    rice = next(food for food in found if food["food_name"] == "Rice (White, Raw)")

    outcome = call(
        "add_pantry_items",
        items=[{"food_id": rice["food_id"], "quantity_grams": 2000, "unit": "kg"}], replace=False,
    )
    assert outcome.ok and outcome.summary == "Added Rice (White, Raw)"
    assert [item["quantity_grams"] for item in call("get_pantry").result["items"]] == [2000]


def test_an_unknown_food_is_not_reported_as_added(call):
    outcome = call(
        "add_pantry_items",
        items=[{"food_id": "rice", "quantity_grams": 2000, "unit": "kg"}], replace=False,
    )
    assert outcome.ok is False and outcome.result["ok"] is False
    assert outcome.summary == "Nothing was saved: 1 food(s) not recognised"
    assert outcome.result["unrecognised_food_ids"] == ["rice"]


def test_a_partly_known_list_says_what_was_missed(call):
    outcome = call("add_pantry_items", replace=False, items=[
        {"food_id": food_id("Onion"), "quantity_grams": 500, "unit": "g"},
        {"food_id": "rice", "quantity_grams": 2000, "unit": "kg"},
    ])
    assert outcome.ok and outcome.summary == "Added Onion; 1 food(s) not recognised"
