"""The authored recipes, checked as data.

No algorithm can tell you how much flour is in a mandazi. What can be checked is
that the table is well formed, that the decisions taken in I2 are actually
followed, and that nothing here is a typo — a misspelt ingredient silently
becomes a dish with a hole in it, and a dish with a hole in it still produces a
shopping list, just a wrong one.
"""

import pytest

from scripts.backfill_recipes import RECIPES, parse
from scripts.backfill_yield_ratios import YIELDS
from scripts.seed_base_ingredients import INGREDIENTS

SEEDED = {row[0] for row in INGREDIENTS}

# Foods already in the catalogue that recipes are allowed to name. Anything
# outside this set and the seeded ingredients is a misspelling.
FROM_THE_CATALOGUE = {"Whole Milk", "Mango", "Orange", "Rice (White, Cooked)"}

# What may be marked optional. A thing you would not make a trip for.
CUPBOARD = {
    "Salt", "Cooking Oil", "Sugar", "Yeast", "Baking Powder", "Cardamom",
    "Cinnamon", "Pilau Masala", "Chilli", "Ginger", "Tea Leaves",
}

PARSED = {
    dish: [parse(entry) for entry in entries] for dish, entries in RECIPES.items()
}


def flat():
    for dish, entries in PARSED.items():
        for name, grams, optional in entries:
            yield dish, name, grams, optional


# ── the table is well formed ──────────────────────────────────────────────────

@pytest.mark.parametrize("dish,name,grams,optional", list(flat()))
def test_every_quantity_is_positive(dish, name, grams, optional):
    assert grams > 0, f"{dish} asks for no {name}"


@pytest.mark.parametrize("dish", sorted(RECIPES))
def test_no_dish_lists_an_ingredient_twice(dish):
    """The expansion sums edges, so a duplicate quietly doubles the quantity."""
    names = [name for name, _, _ in PARSED[dish]]

    assert len(names) == len(set(names))


@pytest.mark.parametrize("dish", sorted(RECIPES))
def test_no_dish_contains_itself(dish):
    assert dish not in {name for name, _, _ in PARSED[dish]}


@pytest.mark.parametrize("dish", sorted(RECIPES))
def test_every_dish_has_something_in_it(dish):
    assert PARSED[dish], f"{dish} has an empty recipe"


@pytest.mark.parametrize("dish,name,grams,optional", list(flat()))
def test_every_ingredient_is_a_food_that_exists(dish, name, grams, optional):
    """Catches the misspelling. The script refuses to run on an unknown name,
    but only after someone has run it."""
    assert name in SEEDED | FROM_THE_CATALOGUE, f"{dish} names an unknown {name!r}"


# ── the decisions from I2 ─────────────────────────────────────────────────────

def test_a_dish_names_the_cooked_food_rather_than_repeating_its_yield():
    """Pilau names cooked rice, which names dry rice. The yield is written once
    and inherited, so correcting how much water rice takes up corrects pilau at
    the same time instead of leaving a second figure here to drift."""
    names = {name for name, _, _ in PARSED["Pilau (Spiced Rice)"]}

    assert "Rice (White, Cooked)" in names
    assert "Rice (White, Raw)" not in names


def test_the_inherited_food_really_does_carry_a_yield():
    """The inheritance is worth nothing if the intermediate is a dead end."""
    assert "Rice (White, Cooked)" in {cooked for cooked, _, _, _ in YIELDS}


@pytest.mark.parametrize(
    "dish,name",
    [(dish, name) for dish, name, _, optional in flat() if optional],
)
def test_only_cupboard_things_are_marked_optional(dish, name):
    """Optional means 'you have this already'. Marking a real ingredient
    optional takes it off the shopping list, which is how someone gets home
    without the beans."""
    assert name in CUPBOARD, f"{dish} treats {name} as a cupboard staple"


@pytest.mark.parametrize("dish", sorted(RECIPES))
def test_no_dish_is_made_entirely_of_things_you_already_have(dish):
    """A recipe whose every line is optional contributes nothing to buy, so the
    dish would vanish off the list rather than shopping as itself."""
    assert any(not optional for _, _, optional in PARSED[dish])


# ── the shape of the result ───────────────────────────────────────────────────

def test_the_dishes_the_user_named_are_all_covered():
    """The complaint that started this: foods you cannot buy."""
    for dish in ["Chai (Kenyan Spiced Tea with Milk)", "Githeri (Maize & Beans)",
                 "Cinnamon Roll"]:
        assert dish in RECIPES


def test_a_shared_ingredient_is_reached_from_several_dishes():
    """The collapse is the point. If flour were only ever named once, the list
    would still be a list of pastries."""
    flour_dishes = {dish for dish, name, _, _ in flat() if name == "Wheat Flour"}

    assert len(flour_dishes) >= 5


def test_recipes_and_yields_do_not_both_claim_the_same_food():
    """One is a composition and the other a conversion. A food with both would
    be expanded twice over and the quantities summed."""
    overlap = set(RECIPES) & {cooked for cooked, _, _, _ in YIELDS}

    assert not overlap, f"claimed by both passes: {overlap}"
