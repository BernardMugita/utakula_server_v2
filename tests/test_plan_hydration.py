import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.new_meal_plan_controller import MealPlanController
from models.calorie_model import CalorieModel
from models.food_model import FoodModel, MealTypeEnum
from models.models import Base

controller = MealPlanController()


# ── _portion_macros: reads a free-form JSON column defensively ────────────────

def test_macros_scale_by_the_ratio():
    breakdown = {
        "protein": {"amount": 10},
        "carbohydrate": {"amount": 20},
        "fat": {"amount": 5},
        "fiber": {"amount": 2},
    }

    macros = controller._portion_macros(breakdown, ratio=2.0)

    assert macros == {"protein_g": 20.0, "carbs_g": 40.0, "fat_g": 10.0, "fiber_g": 4.0}


@pytest.mark.parametrize(
    "description,breakdown",
    [
        ("no breakdown at all", None),
        ("empty breakdown", {}),
        ("nutrient key missing", {"protein": {"amount": 10}}),
        ("nutrient present but null", {"protein": {"amount": 10}, "fat": None}),
        ("amount missing", {"protein": {"amount": 10}, "fat": {}}),
        ("amount is null", {"protein": {"amount": 10}, "fat": {"amount": None}}),
    ],
)
def test_incomplete_breakdowns_do_not_raise(description, breakdown):
    """The column is free-form JSON, so a food can be missing any key. This used
    to index straight into the dict and raise KeyError mid-response."""
    macros = controller._portion_macros(breakdown, ratio=1.0)

    assert macros["fat_g"] == 0.0, description
    assert set(macros) == {"protein_g", "carbs_g", "fat_g", "fiber_g"}


# ── _load_foods_for_plan: one query, not one per item ─────────────────────────

@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    # Only the tables this test touches. Creating the whole metadata would pull
    # in user_metrics, whose server defaults are MySQL-specific
    # ("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP") and cannot be emitted on
    # SQLite. The project targets MySQL, and those defaults are declared so the
    # model matches the live schema rather than a migration silently stripping
    # them.
    Base.metadata.create_all(
        bind=engine,
        tables=[FoodModel.__table__, CalorieModel.__table__],
    )
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def make_food(db, name):
    food = FoodModel(
        id=str(uuid.uuid4()),
        name=name,
        image_url="x",
        macro_nutrient="protein",
        meal_type=MealTypeEnum.SUPPER_OR_LUNCH,
        reference_portion_grams=100,
        allergens=[],
        dietary_tags=[],
        suitable_for_conditions=[],
    )
    db.add(food)
    db.flush()
    db.add(CalorieModel(
        id=str(uuid.uuid4()),
        food_id=food.id,
        total=150,
        breakdown={"protein": {"amount": 10, "calories": 40, "unit": "g"}},
    ))
    db.commit()
    return food


class FakeItem:
    def __init__(self, food_id):
        self.food_id = food_id


class FakeMeal:
    def __init__(self, food_ids):
        self.food_items = [FakeItem(fid) for fid in food_ids]


class FakeDay:
    def __init__(self, food_ids):
        self.meals = [FakeMeal(food_ids)]


def count_queries(db):
    """Count SQL statements issued against this session."""
    statements = []
    event.listen(db.bind, "before_cursor_execute",
                 lambda conn, cursor, stmt, *a: statements.append(stmt))
    return statements


def test_loads_every_food_in_a_single_query(db):
    foods = [make_food(db, f"Food {i}") for i in range(12)]
    day_plans = [FakeDay([f.id for f in foods]) for _ in range(7)]

    statements = count_queries(db)
    loaded = controller._load_foods_for_plan(db, day_plans)

    assert len(loaded) == 12
    assert len(statements) == 1, f"expected one query, got {len(statements)}"


def test_calorie_rows_come_back_on_the_same_query(db):
    """Leaving calories lazy would move the N+1 one level down rather than fix it."""
    food = make_food(db, "Beans")
    day_plans = [FakeDay([food.id])]

    loaded = controller._load_foods_for_plan(db, day_plans)
    db.expunge_all()

    statements = count_queries(db)
    assert loaded[food.id].calories.total == 150
    assert statements == [], "reading calories should not trigger another query"


def test_returns_a_dict_keyed_by_food_id(db):
    food = make_food(db, "Rice")

    loaded = controller._load_foods_for_plan(db, [FakeDay([food.id])])

    assert loaded[food.id].name == "Rice"


def test_an_empty_plan_issues_no_query(db):
    statements = count_queries(db)

    assert controller._load_foods_for_plan(db, []) == {}
    assert statements == []


def test_duplicate_food_references_are_deduplicated(db):
    """The same food appears across many meals and days; it should be fetched once."""
    food = make_food(db, "Ugali")
    day_plans = [FakeDay([food.id, food.id]) for _ in range(7)]

    statements = count_queries(db)
    loaded = controller._load_foods_for_plan(db, day_plans)

    assert len(loaded) == 1
    assert len(statements) == 1


def test_missing_foods_are_simply_absent(db):
    """Hydration skips what it cannot find rather than failing the response."""
    loaded = controller._load_foods_for_plan(db, [FakeDay([str(uuid.uuid4())])])

    assert loaded == {}
