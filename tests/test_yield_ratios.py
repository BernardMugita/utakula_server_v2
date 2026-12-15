"""The authored yields, checked as data rather than as code.

These numbers are the whole point of the batch and no algorithm validates them:
a wrong ratio produces a shopping list that is confidently wrong, which is the
failure this work exists to end. What can be checked is that they are the right
shape — that nothing points the wrong way, nothing is duplicated, and every food
named actually exists.
"""

import pytest

from scripts.backfill_yield_ratios import YIELDS

BY_COOKED = {cooked: (raw, grams) for cooked, raw, grams, _ in YIELDS}

# Cooking either drives water off or takes it up; a ratio of exactly one would
# mean the edge earns nothing, and this file would rather say so than carry it.
SOAKS_UP_WATER = {
    "Ugali (Maize Meal)", "Rice (White, Cooked)", "Rice (Brown, Cooked)",
    "Spaghetti (Cooked)", "Maharagwe (Red Beans)", "Kidney Beans (Cooked)",
    "Njahi (Black Beans)", "Ndengu (Green Grams/Mung Beans)",
    "Cowpeas (Black-eyed Peas, Cooked)", "Lentils (Cooked)",
}


@pytest.mark.parametrize("cooked,raw,grams,note", YIELDS)
def test_every_yield_is_a_positive_quantity(cooked, raw, grams, note):
    assert grams > 0, f"{cooked} would ask you to buy nothing"


@pytest.mark.parametrize("cooked,raw,grams,note", YIELDS)
def test_a_food_never_yields_itself(cooked, raw, grams, note):
    """The database refuses this too, but catching it here names the row."""
    assert cooked != raw


def test_no_cooked_food_is_listed_twice():
    """A second edge for the same pair would be summed by the expansion, so the
    list would quietly ask for double."""
    cooked = [row[0] for row in YIELDS]

    assert len(cooked) == len(set(cooked))


@pytest.mark.parametrize("cooked", sorted(SOAKS_UP_WATER))
def test_things_that_absorb_water_need_less_raw_than_cooked(cooked):
    """Dry rice and beans swell. Getting this backwards is the exact mistake the
    batch is fixing, only louder — it would have you buy three times too much."""
    _, grams = BY_COOKED[cooked]

    assert grams < 100, f"{cooked} claims to need more raw weight than cooked"


@pytest.mark.parametrize(
    "cooked", sorted({row[0] for row in YIELDS} - SOAKS_UP_WATER)
)
def test_things_that_lose_water_need_more_raw_than_cooked(cooked):
    """Greens collapse, meat renders, a shell is thrown away."""
    _, grams = BY_COOKED[cooked]

    assert grams > 100, f"{cooked} claims to need less raw weight than cooked"


@pytest.mark.parametrize("cooked,raw,grams,note", YIELDS)
def test_no_yield_is_absurd(cooked, raw, grams, note):
    """A guard on typos rather than on judgement. Nothing in a kitchen is a
    tenth or ten times its raw weight, so a figure outside this band is a
    misplaced decimal point, not an unusual food."""
    assert 10 <= grams <= 500, f"{cooked} at {grams} g is not a cooking yield"


def test_the_greens_are_not_treated_as_rounding():
    """A leaf is mostly water. Left out, the list sends you home with a third of
    the sukuma the week needs — the same size of error as the rice, which is why
    these are here and cabbage is not."""
    for green in ["Spinach (Cooked)", "Managu (African Nightshade)",
                  "Mchicha (African Spinach)", "Terere (Amaranth Leaves)"]:
        assert BY_COOKED[green][1] >= 200


def test_foods_whose_weight_barely_changes_are_left_alone():
    """Cabbage and carrots hold their weight. An edge multiplying by about one
    is a row nobody can check and nobody benefits from."""
    listed = {row[0] for row in YIELDS}

    assert "Cabbage (Cooked)" not in listed
    assert "Carrots (Cooked)" not in listed


def test_composite_dishes_are_left_to_the_recipes():
    """Uji and Matumbo are assembled from several things, so a single ratio
    would misrepresent them. They belong to the recipe pass, not this one."""
    listed = {row[0] for row in YIELDS}

    for dish in ["Uji (Porridge)", "Matumbo (Tripe Stew)", "Pilau (Spiced Rice)",
                 "Githeri (Maize & Beans)", "Irio (Mashed Potatoes with Peas and Corn)"]:
        assert dish not in listed
