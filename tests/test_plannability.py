"""Base ingredients are foods, and must never be served as one.

Flour, dry rice and cooking oil are rows in `foods` so they can be bought and
kept in a pantry. That is the whole reason they exist. But a plate of wheat
flour is not a meal, and the moment they were seeded the generator became one
mistake away from offering 300 g of it as a staple.

The rule is enforced three times over — in SQL at the controller, in the pool
the dietary filter hands back, and inside the generator itself — and these
tests check the two that are reachable without a database. The repetition is
deliberate: the last of the three is an invariant rather than a duplicate,
because every route into generation passes through it and a pool assembled
somewhere that forgot still cannot put flour on a plate.
"""

import asyncio
import uuid

import pytest

from controllers.helpers.food_roles import FoodRole, resolve_role
from controllers.helpers.meal_plan_helpers import (
    MIN_VIABLE_FOODS,
    MealPlanHelpers,
)
from controllers.helpers.pantry_ledger import PantryLedger, Shortfall
from tests.test_meal_plan_generation import food, library
from tests.test_pantry import generate, stock
from utils.enums import BodyGoal

filter_foods = MealPlanHelpers.filter_with_diagnostics


def ingredient(name, meal_type="lunch or supper", macro="carbohydrate",
               protein=10, carbs=72, fat=1) -> "FoodRead":
    """A shoppable, storable food that is not a meal.

    Deliberately dense and well balanced. A weak candidate would pass these
    tests by never being chosen rather than by being excluded.
    """
    return food(name, meal_type, macro, protein, carbs, fat).model_copy(
        update={"is_plannable": False}
    )


def ingredients():
    return [
        ingredient("Wheat Flour"),
        ingredient("Maize Flour (Unga)"),
        ingredient("Rice (White, Raw)"),
        ingredient("Red Beans (Dry)", macro="protein", protein=22, carbs=60, fat=1),
        ingredient("Cooking Oil", macro="fat", protein=0, carbs=0, fat=100),
        ingredient("Sugar", "breakfast or snack", protein=0, carbs=100, fat=0),
    ]


# ── the pool the filter hands back ────────────────────────────────────────────

def test_ingredients_are_dropped_whether_or_not_anything_else_is():
    """The early return for a user with no dietary requirements was its own
    path through the function, and skipping it here would have let the whole
    catalogue through untouched for most users."""
    pool = library() + ingredients()

    unrestricted = filter_foods([], [], [], pool)
    restricted = filter_foods([], ["dairy"], [], pool)

    for outcome in (unrestricted, restricted):
        assert all(f.is_plannable for f in outcome.foods)
        assert outcome.excluded_as_ingredient == len(ingredients())


def test_the_input_is_still_reported_as_considered():
    """`considered` is what was handed in. Netting the ingredients out of it
    would make the log read as though they had never been fetched."""
    pool = library() + ingredients()

    outcome = filter_foods([], [], [], pool)

    assert outcome.considered == len(pool)
    assert outcome.remaining == len(library())


def test_ingredients_are_not_blamed_on_the_user():
    """`explain()` names the requirement that bit hardest so the user can relax
    it. Flour is not something they asked for and not something they can undo.

    The fixture carries the allergen on purpose: reaching the dietary pass at
    all would have these counted as six foods the user's allergy cost them,
    and the advice that follows would be to relax an allergy that was never
    what stood in the way.
    """
    wheaty = [f.model_copy(update={"allergens": ["gluten"]}) for f in ingredients()]

    outcome = filter_foods([], ["gluten"], [], wheaty)

    assert outcome.excluded_as_ingredient == len(wheaty)
    assert outcome.excluded_by_allergen == 0
    assert outcome.excluded_by_restriction == 0
    assert outcome.excluded_by_condition == 0
    assert outcome.dominant_constraint() is None


def test_ingredients_cannot_pad_a_pool_into_viability():
    """The reason this is not merely cosmetic. A user left with too few real
    foods gets told so and offered a way out; counting ingredients towards the
    threshold would instead hand them a week drawn from five foods, repeating
    across every day, with nothing to say why."""
    real = [food(f"Food {i}", "lunch or supper", "protein", 20, 5, 5)
            for i in range(MIN_VIABLE_FOODS - 3)]
    padding = [ingredient(f"Flour {i}") for i in range(6)]

    assert len(real) + len(padding) >= MIN_VIABLE_FOODS

    assert filter_foods([], [], [], real + padding).is_viable is False


def test_a_real_pool_is_still_viable_alongside_ingredients():
    assert filter_foods([], [], [], library() + ingredients()).is_viable is True


def test_summary_accounts_for_every_food_it_dropped():
    pool = library() + ingredients()

    summary = filter_foods([], [], [], pool).summary()

    assert f"{len(library())}/{len(pool)}" in summary
    assert f"ingredients -{len(ingredients())}" in summary


# ── the invariant inside the generator ────────────────────────────────────────

def week(food_list):
    return asyncio.run(
        MealPlanHelpers.generate_user_meal_plan(
            None, food_list, 2200, BodyGoal.MAINTENANCE.name,
            seed_parts=("plannability", 2026, 32),
        )
    )


def served(days):
    return {
        item.name
        for day in days
        for items in day["meal_plan"].values()
        for item in items
    }


def test_the_generator_refuses_an_ingredient_it_is_handed_directly():
    """Not a repeat of the filter above — this is the path a caller takes when
    it builds its own pool, which is how the seeded ingredients would reach a
    plate at all."""
    names = {f.name for f in ingredients()}

    assert not (served(week(library() + ingredients())) & names)


def test_a_pool_of_nothing_but_ingredients_yields_no_food():
    """Preferable to a week of flour. An empty plan is visibly wrong; a plan of
    ingredients looks like a plan."""
    assert served(week(ingredients())) == set()


def test_dropping_them_does_not_cost_the_week_its_meals():
    """The excluded foods must be excluded, not the pool emptied around them."""
    with_ingredients = week(library() + ingredients())
    without = week(library())

    assert served(with_ingredients) == served(without)
    assert all(day["total_calories"] > 0 for day in with_ingredients)


def test_the_pantry_will_not_serve_stock_it_should_only_shop_for():
    """Once the pantry holds ingredients — which is the point of seeding them —
    a food can be in stock and still not be dinner.

    The flour is given stock deliberately. Without it the ledger would rule the
    food out for having none left, and the test would pass without ever
    reaching the thing it is meant to check.
    """
    ledger, foods, catalogue = stock(Ugali=6000, Chicken=4000, Cabbage=3000)
    flour = ingredient("Wheat Flour")
    ledger.restore(flour.food_id, 9000.0)

    assert ledger.can_supply(flour.food_id), "the fixture must be servable stock"

    result = generate(ledger, foods + [flour], catalogue + [flour])
    names = {
        item.name
        for day in result.days
        for items in day["meal_plan"].values()
        for item in items
    }

    assert "Wheat Flour" not in names
    assert names, "excluding it must not empty the week"


# ── the shortfall suggestions ─────────────────────────────────────────────────

def test_the_shortfall_list_suggests_meals_rather_than_ingredients():
    """This list answers "what would fill Tuesday's supper", so an ingredient
    here answers a different question — the one the expanded shopping list is
    for, and only after a dish has been chosen."""
    flour = ingredient("Wheat Flour")
    assert resolve_role(flour) is FoodRole.STAPLE, "the fixture must compete"

    # Ahead of the real staples: only three suggestions are returned, so an
    # ingredient appended last would fall off the end and the test would pass
    # without the exclusion doing any of the work.
    entries = MealPlanHelpers._shopping_list(
        [Shortfall(day="Monday", meal="supper", role=FoodRole.STAPLE.value,
                   needed_grams=150.0)],
        [flour] + library(),
        PantryLedger.from_items([]),
    )

    assert entries, "a shortfall should produce an entry"
    for entry in entries:
        assert "Wheat Flour" not in entry["suggestions"]
        assert entry["suggestions"], "excluding it must not empty the list"
