import asyncio
import types
from datetime import datetime, timedelta

import pytest

from controllers.helpers.food_roles import FoodRole, Meal, resolve_role
from controllers.helpers.meal_plan_helpers import MealPlanHelpers, PantryPlanResult
from controllers.helpers.pantry_ledger import (
    MIN_USABLE_GRAMS,
    PantryLedger,
    Shortfall,
    waste_penalty,
)
from tests.test_meal_plan_generation import library
from utils.enums import BodyGoal


def stock(**grams_by_name):
    """Build a ledger, the stocked candidates, and the library they came from.

    The library is built once and shared: each call to library() mints fresh
    ids, so two separate calls would describe different foods and nothing would
    match by id.
    """
    catalogue = library()
    foods = {f.name: f for f in catalogue}
    items = [
        types.SimpleNamespace(
            food_id=foods[name].food_id, quantity_grams=grams, expires_at=None
        )
        for name, grams in grams_by_name.items()
    ]
    return (
        PantryLedger.from_items(items),
        [foods[name] for name in grams_by_name],
        catalogue,
    )


def generate(ledger, foods, catalogue=None, calories=2200,
             goal=BodyGoal.MAINTENANCE.name) -> PantryPlanResult:
    return asyncio.run(
        MealPlanHelpers.generate_from_pantry(
            foods, ledger, calories, goal,
            library=catalogue if catalogue is not None else foods,
            seed_parts=("p", 2026, 32),
        )
    )


# ── the ledger ────────────────────────────────────────────────────────────────

def test_stock_is_summed_per_food():
    ledger = PantryLedger.from_items([
        types.SimpleNamespace(food_id="rice", quantity_grams=500, expires_at=None),
        types.SimpleNamespace(food_id="rice", quantity_grams=300, expires_at=None),
    ])
    assert ledger.available("rice") == 800


def test_taking_decrements_what_is_left():
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=500, expires_at=None)]
    )

    assert ledger.take("rice", 200) == 200
    assert ledger.available("rice") == 300


def test_a_take_can_never_exceed_stock():
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=100, expires_at=None)]
    )

    assert ledger.take("rice", 500) == 100
    assert ledger.available("rice") == 0


def test_taking_from_nothing_yields_nothing():
    assert PantryLedger().take("ghost", 100) == 0.0


def test_restoring_returns_stock():
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=500, expires_at=None)]
    )
    ledger.take("rice", 300)
    ledger.restore("rice", 100)

    assert ledger.available("rice") == 300


@pytest.mark.parametrize(
    "have,want,expected",
    [(500, 200, True), (200, 200, True), (100, 200, False), (0, 200, False)],
)
def test_can_supply_reflects_what_is_left(have, want, expected):
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=have, expires_at=None)]
    )
    assert ledger.can_supply("rice", want) is expected


def test_a_scrap_of_stock_is_not_a_portion():
    """Below the usable floor a food should stop being offered rather than
    appear as a 5 g garnish."""
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=MIN_USABLE_GRAMS - 1, expires_at=None)]
    )
    assert ledger.can_supply("rice") is False


def test_cap_never_exceeds_the_request_or_the_stock():
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=150, expires_at=None)]
    )
    assert ledger.cap("rice", 400) == 150
    assert ledger.cap("rice", 100) == 100


# ── expiry ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "days_out,expect_lower_than",
    [(0, 0.1), (1, 0.2), (3, 0.5), (7, 1.01), (30, 1.01)],
)
def test_waste_penalty_rises_with_time_remaining(days_out, expect_lower_than):
    now = datetime(2026, 8, 9)
    ledger = PantryLedger.from_items([
        types.SimpleNamespace(
            food_id="milk", quantity_grams=500, expires_at=now + timedelta(days=days_out)
        )
    ])
    assert waste_penalty(ledger, "milk", now) < expect_lower_than


def test_food_without_an_expiry_sits_in_the_middle():
    """No date should neither jump the queue nor be avoided."""
    ledger = PantryLedger.from_items(
        [types.SimpleNamespace(food_id="rice", quantity_grams=500, expires_at=None)]
    )
    assert waste_penalty(ledger, "rice") == 0.5


def test_expired_food_is_most_urgent():
    now = datetime(2026, 8, 9)
    ledger = PantryLedger.from_items([
        types.SimpleNamespace(food_id="milk", quantity_grams=500, expires_at=now - timedelta(days=2))
    ])
    assert waste_penalty(ledger, "milk", now) == 0.0


# ── generating from stock ─────────────────────────────────────────────────────

def test_a_generous_pantry_covers_the_week():
    ledger, foods, catalogue = stock(
        Ugali=5000, Rice=5000, Chapati=5000, Bread=5000, Porridge=5000,
        **{"Beef Stew": 5000, "Tilapia": 5000, "Chicken": 5000, "Eggs": 5000,
           "Sukuma Wiki": 5000, "Cabbage": 5000, "Banana": 3000, "Tea": 3000},
    )

    result = generate(ledger, foods, catalogue)

    assert len(result.days) == 7
    assert result.fully_covered is True
    assert result.days_covered == 7
    assert result.shopping_list == []


def test_allocations_never_exceed_the_stock_available():
    """The invariant the whole feature rests on."""
    quantities = {"Ugali": 900, "Chicken": 700, "Sukuma Wiki": 400, "Bread": 600, "Eggs": 500}
    ledger, foods, catalogue = stock(**quantities)
    names = {str(f.food_id): f.name for f in foods}

    generate(ledger, foods, catalogue)

    for food_id, taken in ledger.taken.items():
        assert taken <= quantities[names[food_id]] + 0.1, f"over-allocated {names[food_id]}"
        assert ledger.remaining[food_id] >= -0.1


def test_a_thin_pantry_returns_partial_coverage():
    ledger, foods, catalogue = stock(Ugali=400, Chicken=300)

    result = generate(ledger, foods, catalogue)

    assert len(result.days) == 7
    assert result.fully_covered is False
    assert 0 <= result.days_covered < 7
    assert result.shortfalls


def test_partial_coverage_explains_itself_in_meals():
    """Coverage is counted in meals: a pantry with no breakfast still produces
    good lunches, and calling that "no days covered" is useless to the user."""
    ledger, foods, catalogue = stock(Ugali=400, Chicken=300)

    result = generate(ledger, foods, catalogue)

    assert result.meals_total == 21
    assert 0 < result.meals_covered < 21
    assert str(result.meals_covered) in result.summary()


def test_a_pantry_missing_only_breakfast_still_reports_its_lunches():
    """The real case that exposed this: history-seeded pantries hold lunch and
    supper foods, so every day had one unfilled slot and coverage read zero."""
    ledger, foods, catalogue = stock(
        Ugali=9000, Rice=9000, Cabbage=9000,
        **{"Beef Stew": 9000, "Chicken": 9000, "Sukuma Wiki": 9000},
    )

    result = generate(ledger, foods, catalogue)

    assert result.meals_covered >= 14, "lunches and suppers should be covered"
    assert "breakfast" in result.uncovered_meals()
    assert "lunch" in result.summary()


def test_a_shopping_list_names_what_ran_out():
    ledger, foods, catalogue = stock(Ugali=8000, Chicken=200)

    result = generate(ledger, foods, catalogue)
    roles = {entry["role"] for entry in result.shopping_list}

    assert FoodRole.PROTEIN.value in roles


def test_shopping_list_never_suggests_food_still_in_stock():
    """Telling someone to buy what they already have is noise. A food they have
    *run out* of is fair game — that is exactly what they need to restock."""
    ledger, foods, catalogue = stock(Ugali=8000, Chicken=200, Tea=8000)

    result = generate(ledger, foods, catalogue)

    # Evaluated after the week is built: what matters is what is left over at
    # the end, not what was there at the start.
    still_stocked = {
        f.name for f in foods if ledger.can_supply(f.food_id)
    }
    assert still_stocked, "the fixture should leave something on the shelf"

    assert result.shopping_list, "a thin pantry should produce a list"
    for entry in result.shopping_list:
        assert entry["needed_grams"] > 0
        assert not (set(entry["suggestions"]) & still_stocked)


def test_only_stocked_foods_appear_in_the_plan():
    ledger, foods, catalogue = stock(Ugali=6000, Chicken=4000, Cabbage=3000)
    allowed = {f.name for f in foods}

    result = generate(ledger, foods, catalogue)

    for day in result.days:
        for meal in Meal:
            for item in day["meal_plan"][meal.value]:
                assert item.name in allowed, f"{item.name} is not in the pantry"


def test_an_empty_pantry_produces_no_food():
    result = generate(PantryLedger(), [])

    assert len(result.days) == 7
    assert all(day["total_calories"] == 0 for day in result.days)
    assert result.days_covered == 0


def test_food_near_expiry_is_used_before_food_that_keeps():
    """Two interchangeable staples; the one going off should be eaten first."""
    now = datetime.utcnow()
    foods = {f.name: f for f in library()}
    ledger = PantryLedger.from_items([
        types.SimpleNamespace(food_id=foods["Rice"].food_id, quantity_grams=3000,
                              expires_at=now + timedelta(days=1)),
        types.SimpleNamespace(food_id=foods["Ugali"].food_id, quantity_grams=3000,
                              expires_at=now + timedelta(days=60)),
    ])
    candidates = [foods["Rice"], foods["Ugali"], foods["Chicken"]]
    ledger.remaining[str(foods["Chicken"].food_id)] = 4000

    generate(ledger, candidates)

    assert ledger.taken.get(str(foods["Rice"].food_id), 0) > 0


# ── the result object ─────────────────────────────────────────────────────────

def test_days_covered_counts_only_untouched_days():
    result = PantryPlanResult(
        days=[{"day": d} for d in ["Sunday", "Monday", "Tuesday"]],
        shortfalls=[Shortfall(day="Monday", meal="lunch", role="protein", needed_grams=150)],
        shopping_list=[],
    )

    assert result.days_covered == 2
    assert result.fully_covered is False


def test_full_coverage_says_so():
    result = PantryPlanResult(days=[{"day": "Sunday"}], shortfalls=[], shopping_list=[])

    assert result.fully_covered is True
    assert "whole week" in result.summary()


def test_a_shortfall_describes_itself_in_plain_words():
    described = Shortfall(day="Friday", meal="supper", role="protein", needed_grams=150).describe()

    assert "Friday" in described and "protein" in described
