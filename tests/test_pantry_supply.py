"""Stock that has not been cooked yet.

The ledger used to answer "do you have any githeri". That was right while a
pantry could only hold finished dishes; once it can hold maize and beans it is
the wrong question, because a kitchen with maize and beans in it can put
githeri on the table.

These check the new answer: what could be served, what it costs to serve it,
and — the part with teeth — that resizing a portion gives back exactly what it
took, whether that was the dish or four of its ingredients.
"""

import types

import pytest

from controllers.helpers.pantry_ledger import (
    MIN_USABLE_GRAMS,
    PantryLedger,
    Recipes,
)


def edge(ingredient, grams, optional=False):
    return types.SimpleNamespace(
        ingredient_id=ingredient, grams_per_reference=grams, optional=optional
    )


def food(name, *, ingredients=(), reference=100):
    return types.SimpleNamespace(
        food_id=name, reference_portion_grams=reference, ingredients=list(ingredients)
    )


# Mandazi is flour, milk and sugar with oil you can do without; pilau names the
# cooked rice, which names the dry — the inheritance decided in I2.
KITCHEN = Recipes.from_foods([
    food("mandazi", ingredients=[
        edge("flour", 48), edge("milk", 14), edge("sugar", 12),
        edge("oil", 10, optional=True),
    ]),
    food("croissant", ingredients=[edge("flour", 45), edge("butter", 22)]),
    food("pilau", ingredients=[edge("cooked-rice", 62), edge("beef", 18)]),
    food("cooked-rice", ingredients=[edge("dry-rice", 35)]),
])


def ledger(recipes=KITCHEN, **grams):
    items = [
        types.SimpleNamespace(food_id=name, quantity_grams=amount, expires_at=None)
        for name, amount in grams.items()
    ]
    return PantryLedger.from_items(items, recipes=recipes)


# ── what could be served ─────────────────────────────────────────────────────

def test_a_dish_you_have_the_ingredients_for_can_be_served():
    """The whole point. Saying "no mandazi" to someone holding flour, milk and
    sugar is how a full pantry reads as an empty one."""
    pantry = ledger(flour=480, milk=140, sugar=120)

    assert pantry.available("mandazi") == 0
    assert pantry.producible("mandazi") == 1000
    assert pantry.can_supply("mandazi") is True


def test_the_scarcest_ingredient_sets_the_limit():
    """Two kilos of flour and one egg makes what one egg allows."""
    pantry = ledger(flour=4800, milk=140, sugar=1200)

    assert pantry.producible("mandazi") == 1000


@pytest.mark.parametrize("missing", ["flour", "milk", "sugar"])
def test_a_missing_ingredient_means_the_dish_cannot_be_made(missing):
    have = {"flour": 480, "milk": 140, "sugar": 120}
    have.pop(missing)

    assert ledger(**have).producible("mandazi") == 0


def test_a_missing_cupboard_item_does_not_stop_anything():
    """You can make mandazi without oil, and a pantry that refused to on those
    grounds would be useless."""
    assert ledger(flour=480, milk=140, sugar=120).producible("mandazi") == 1000


def test_a_recipe_of_nothing_but_cupboard_items_makes_nothing():
    """Food cannot be conjured out of salt."""
    recipes = Recipes.from_foods([
        food("seasoning", ingredients=[edge("salt", 50, optional=True)])
    ])

    assert ledger(recipes, salt=5000).producible("seasoning") == 0


def test_cooked_and_cookable_add_up():
    pantry = ledger(mandazi=200, flour=480, milk=140, sugar=120)

    assert pantry.available("mandazi") == 200
    assert pantry.supply("mandazi") == 1200


def test_supply_reaches_through_an_intermediate():
    """Pilau names cooked rice, which names dry rice. Stopping at the first step
    would report no pilau for a kitchen holding rice and beef."""
    pantry = ledger(**{"dry-rice": 217, "beef": 180})

    assert pantry.producible("pilau") == 1000


def test_stock_of_the_middle_step_counts_too():
    pantry = ledger(**{"cooked-rice": 620, "beef": 180})

    assert pantry.producible("pilau") == 1000


def test_a_food_with_no_recipe_is_only_ever_what_is_on_the_shelf():
    assert ledger(flour=500).supply("flour") == 500
    assert ledger(flour=500).producible("flour") == 0


def test_a_ledger_with_no_recipes_behaves_as_it_always_did():
    """A caller that has not loaded the catalogue gets the old answers rather
    than a worse version of the new ones."""
    pantry = ledger(recipes=Recipes(), flour=480, milk=140, sugar=120)

    assert pantry.producible("mandazi") == 0
    assert pantry.can_supply("mandazi") is False


def test_candidates_include_what_could_be_cooked():
    pantry = ledger(flour=480, milk=140, sugar=120)
    candidates = [types.SimpleNamespace(food_id=n) for n in ["mandazi", "croissant"]]

    assert [f.food_id for f in pantry.usable_foods(candidates)] == ["mandazi"]


def test_a_loop_in_the_graph_answers_rather_than_hanging():
    """The server refuses to write one. This is about surviving data the app did
    not create."""
    recipes = Recipes.from_foods([
        food("a", ingredients=[edge("b", 100)]),
        food("b", ingredients=[edge("a", 100)]),
    ])

    assert ledger(recipes, c=500).producible("a") == 0


# ── spending it ──────────────────────────────────────────────────────────────

def test_serving_a_dish_spends_its_ingredients():
    pantry = ledger(flour=480, milk=140, sugar=120)

    assert pantry.take("mandazi", 500) == 500

    assert pantry.available("flour") == 240
    assert pantry.available("milk") == 70
    assert pantry.available("sugar") == 60


def test_what_is_already_cooked_goes_first():
    """Least work, and the soonest to spoil."""
    pantry = ledger(mandazi=200, flour=480, milk=140, sugar=120)

    assert pantry.take("mandazi", 500) == 500

    assert pantry.available("mandazi") == 0
    # Only the remaining 300 g came out of the ingredients.
    assert pantry.available("flour") == 336


def test_a_cupboard_item_is_used_when_there_is_some():
    pantry = ledger(flour=480, milk=140, sugar=120, oil=100)

    pantry.take("mandazi", 500)

    assert pantry.available("oil") == 50


def test_serving_takes_what_it_can_when_it_cannot_take_it_all():
    pantry = ledger(flour=480, milk=140, sugar=12)

    assert pantry.take("mandazi", 500) == 100


def test_a_second_dish_finds_the_bag_already_half_used():
    """Two dishes drawing on one bag of flour are each quoted the whole bag,
    which is right for either alone. Spending is what settles it."""
    pantry = ledger(flour=480, milk=140, sugar=120, butter=220)

    assert pantry.producible("mandazi") == 1000
    assert pantry.producible("croissant") == 1000

    assert pantry.take("mandazi", 1000) == 1000
    assert pantry.producible("croissant") == 0


def test_spending_reaches_all_the_way_down():
    pantry = ledger(**{"dry-rice": 217, "beef": 180})

    assert pantry.take("pilau", 1000) == 1000
    assert pantry.available("dry-rice") == 0
    assert pantry.available("beef") == 0


# ── giving it back ───────────────────────────────────────────────────────────

def test_shrinking_a_portion_returns_what_it_cost():
    """Reconciliation resizes portions after the fact. Returning the wrong
    thing — or the right amount of the wrong food — silently invents stock."""
    pantry = ledger(flour=480, milk=140, sugar=120)
    pantry.take("mandazi", 500)

    pantry.restore("mandazi", 200)

    assert pantry.available("flour") == 336
    assert pantry.available("milk") == 98
    assert pantry.available("sugar") == 84


def test_giving_everything_back_leaves_the_shelf_as_it_was():
    pantry = ledger(flour=480, milk=140, sugar=120, oil=100)
    before = dict(pantry.remaining)

    pantry.take("mandazi", 750)
    pantry.restore("mandazi", 750)

    assert pantry.remaining == before


def test_giving_back_a_mixed_serving_unwinds_the_ingredients_first():
    """Cooked first in, last out. Returning the cooked dish while an ingredient
    it did not use is still spent would leave both figures wrong."""
    pantry = ledger(mandazi=200, flour=480, milk=140, sugar=120)
    pantry.take("mandazi", 500)

    pantry.restore("mandazi", 300)

    assert pantry.available("mandazi") == 0
    assert pantry.available("flour") == 480


def test_the_whole_round_trip_returns_the_dish_too():
    pantry = ledger(mandazi=200, flour=480, milk=140, sugar=120)
    before = dict(pantry.remaining)

    pantry.take("mandazi", 500)
    pantry.restore("mandazi", 500)

    assert pantry.remaining == before


def test_restoring_something_never_taken_still_credits_it():
    """Callers seed stock this way, and a ledger built before any of this had
    nothing else it could mean."""
    pantry = ledger()

    pantry.restore("flour", 900)

    assert pantry.available("flour") == 900


def test_a_helping_too_small_to_serve_costs_nothing():
    """`_fill_slot` abandons a portion under the minimum. The ingredients it
    provisionally spent have to come back, or a week of near-misses empties a
    pantry that was never served from."""
    pantry = ledger(flour=4.8, milk=1.4, sugar=1.2)

    served = pantry.take("mandazi", 50)
    assert served < MIN_USABLE_GRAMS

    pantry.restore("mandazi", served)
    assert pantry.available("flour") == 4.8


# ── when two parts of a dish meet again below it ─────────────────────────────

# A stew of sauce and paste, both made from the one box of tomatoes. Quoting
# each ingredient against the whole box says the stew can be twice what it can.
# No dish in the catalogue is shaped like this; the ledger has to survive one
# that is.
SHARED = Recipes.from_foods([
    food("stew", ingredients=[edge("sauce", 50), edge("paste", 50)]),
    food("sauce", ingredients=[edge("tomato", 100)]),
    food("paste", ingredients=[edge("tomato", 100)]),
])


def test_the_quote_is_an_upper_bound_and_says_so():
    assert ledger(SHARED, tomato=100).producible("stew") == 200


def test_asking_for_more_than_is_there_serves_what_is_there():
    """Not nothing. Abandoning the attempt with the tomatoes already spent would
    be worse than either — it would lose a meal and the ingredients for it."""
    pantry = ledger(SHARED, tomato=100)

    assert pantry.take("stew", 200) == 100
    assert pantry.available("tomato") == 0


def test_and_it_still_gives_back_exactly_what_it_took():
    pantry = ledger(SHARED, tomato=100)
    pantry.take("stew", 200)

    pantry.restore("stew", 100)

    assert pantry.available("tomato") == 100


def test_serving_never_exceeds_what_the_shelf_can_actually_cover():
    """The direction that matters. Over-serving puts food on a plan the user
    cannot cook; under-serving only costs them a portion."""
    pantry = ledger(SHARED, tomato=100)

    assert pantry.take("stew", 500) <= 100


# ── the invariant a week of planning leans on ────────────────────────────────

def test_stock_is_never_conjured_or_lost_across_a_week_of_planning():
    """Building a week is hundreds of interleaved takes and resizes across
    dishes sharing a shelf. Two things must hold throughout: nothing goes
    negative, and what is left plus what was spent is what was there."""
    import random

    pantry = ledger(flour=2000, milk=800, sugar=600, butter=400,
                    **{"dry-rice": 900, "beef": 700, "oil": 300})
    opening = sum(pantry.remaining.values())

    rng = random.Random(12)
    outstanding = {}

    for _ in range(400):
        dish = rng.choice(["mandazi", "croissant", "pilau", "cooked-rice"])

        if outstanding.get(dish, 0) > 0 and rng.random() < 0.4:
            back = min(outstanding[dish], rng.uniform(1, 200))
            pantry.restore(dish, back)
            outstanding[dish] -= back
        else:
            got = pantry.take(dish, pantry.cap(dish, rng.uniform(1, 300)))
            outstanding[dish] = outstanding.get(dish, 0) + got

        assert all(grams >= -0.05 for grams in pantry.remaining.values()), (
            "a shelf went negative"
        )

    closing = sum(pantry.remaining.values())
    spent = sum(pantry.taken.values())

    # Every figure is rounded to a tenth of a gram as it is written, so a few
    # hundred operations drift by a fraction of a gram. Anything larger is a
    # leak rather than rounding.
    assert abs(closing + spent - opening) < 1.0


# ── generating a week out of a shop ──────────────────────────────────────────

def week_from(recipes, library, **grams):
    import asyncio
    from controllers.helpers.meal_plan_helpers import MealPlanHelpers
    from utils.enums import BodyGoal

    return asyncio.run(MealPlanHelpers.generate_from_pantry(
        library, ledger(recipes, **grams), 2200, BodyGoal.MAINTENANCE.name,
        seed_parts=("supply", 2026, 32),
    ))


def test_a_pantry_of_ingredients_produces_a_week():
    """The whole batch, end to end: a shop of flour, milk, sugar and rice with
    not one cooked thing in it, and a plan comes out."""
    from tests.test_meal_plan_generation import food as make_food, library

    catalogue = library()
    by_name = {f.name: f for f in catalogue}

    recipes = Recipes.from_foods([
        types.SimpleNamespace(
            food_id=by_name["Bread"].food_id,
            reference_portion_grams=100,
            ingredients=[edge(str(by_name["Ugali"].food_id), 60)],
        )
    ])

    result = week_from(
        recipes, catalogue, **{str(by_name["Ugali"].food_id): 9000,
                               str(by_name["Chicken"].food_id): 9000,
                               str(by_name["Cabbage"].food_id): 9000}
    )
    served = {
        item.name
        for day in result.days
        for items in day["meal_plan"].values()
        for item in items
    }

    # Bread is not in stock by a gram, and is on the plan because it can be made.
    assert "Bread" in served


def test_the_shortfall_does_not_send_you_shopping_for_what_you_can_cook():
    """Telling someone to buy mandazi when they have the flour, milk and sugar
    for it is the noise the list exists to avoid."""
    from controllers.helpers.meal_plan_helpers import MealPlanHelpers
    from controllers.helpers.pantry_ledger import Shortfall
    from tests.test_meal_plan_generation import library

    catalogue = library()
    by_name = {f.name: f for f in catalogue}
    bread, ugali = by_name["Bread"], by_name["Ugali"]

    recipes = Recipes.from_foods([
        types.SimpleNamespace(
            food_id=bread.food_id, reference_portion_grams=100,
            ingredients=[edge(str(ugali.food_id), 60)],
        )
    ])
    pantry = ledger(recipes, **{str(ugali.food_id): 9000})

    entries = MealPlanHelpers._shopping_list(
        [Shortfall(day="Monday", meal="breakfast", role="staple", needed_grams=150.0)],
        catalogue, pantry,
    )

    assert entries
    assert "Bread" not in entries[0]["suggestions"]
