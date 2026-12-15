"""Totalling a blend from what is actually in it.

The first cut read the blend's cached calorie row and multiplied it by the
serving scale. That is right only when nothing has changed — but a swap does
change things, so a dairy-free blend that had lost most of its protein still
reported the original 30 g. Everything is totalled from the ingredient list in
hand now, and these tests pin that the arithmetic still reproduces the
authored recipes when nothing has been swapped.
"""

import types

import pytest

from controllers.helpers.blend_nutrition import (
    allergen_union,
    dominant_macro,
    macro_amount,
    scale_food_macros,
    total_nutrition,
)

# Per 100 g, as seeded into the library.
LIBRARY = {
    "Rolled Oats": (389, 66.3, 16.9, 6.9, 10.6, []),
    "Banana": (89, 23.0, 1.1, 0.3, 2.6, []),
    "Groundnuts (Roasted)": (585, 16.1, 25.8, 49.2, 8.5, ["peanuts"]),
    "Honey": (304, 82.4, 0.3, 0.0, 0.2, []),
    "Whole Milk": (61, 4.8, 3.3, 3.3, 0.0, ["dairy"]),
    "Skim Milk Powder": (362, 51.6, 36.2, 0.8, 0.0, ["dairy"]),
}


def food(name, reference_portion_grams=100):
    """A duck-typed stand-in — the helpers read by attribute, not by schema."""
    kcal, carbs, protein, fat, fiber, allergens = LIBRARY[name]
    return types.SimpleNamespace(
        name=name,
        reference_portion_grams=reference_portion_grams,
        allergens=allergens,
        calories=types.SimpleNamespace(
            total=kcal,
            breakdown={
                "carbohydrate": {"amount": carbs, "calories": carbs * 4, "unit": "g"},
                "protein": {"amount": protein, "calories": protein * 4, "unit": "g"},
                "fat": {"amount": fat, "calories": fat * 9, "unit": "g"},
                "fiber": {"amount": fiber, "calories": fiber * 2, "unit": "g"},
            },
        ),
    )


NGUVU = [
    (food("Rolled Oats"), 40.0),
    (food("Banana"), 100.0),
    (food("Groundnuts (Roasted)"), 20.0),
    (food("Honey"), 15.0),
    (food("Whole Milk"), 250.0),
    (food("Skim Milk Powder"), 25.0),
]


# ── one ingredient ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "grams,expected_kcal",
    [
        (100.0, 389.0),
        (40.0, 155.6),
        (0.0, 0.0),
        (200.0, 778.0),
    ],
)
def test_a_single_ingredient_scales_linearly(grams, expected_kcal):
    kcal, _ = scale_food_macros(food("Rolled Oats"), grams)
    assert kcal == pytest.approx(expected_kcal, abs=0.1)


def test_nutrition_comes_off_the_food_s_own_reference_portion():
    """Not per 100 g. A food declaring a 250 g reference means 250 g."""
    per_250 = food("Whole Milk", reference_portion_grams=250)

    kcal, _ = scale_food_macros(per_250, 250.0)

    assert kcal == pytest.approx(61.0, abs=0.1)


def test_a_food_with_no_calorie_row_contributes_nothing_rather_than_crashing():
    bare = types.SimpleNamespace(reference_portion_grams=100, calories=None)

    kcal, amounts = scale_food_macros(bare, 50.0)

    assert kcal == 0.0
    assert all(value == 0.0 for value in amounts.values())


# ── a whole blend ─────────────────────────────────────────────────────────────

def test_totalling_from_ingredients_reproduces_the_seeded_recipe():
    """Nguvu was seeded at 650 kcal / 90.0 C / 30.4 P / 21.4 F. Recomputing
    from its edges has to land on the same drink."""
    kcal, breakdown = total_nutrition(NGUVU)

    assert kcal == pytest.approx(650, abs=1)
    assert macro_amount(breakdown, "carbohydrate") == pytest.approx(90.0, abs=0.2)
    assert macro_amount(breakdown, "protein") == pytest.approx(30.4, abs=0.2)
    assert macro_amount(breakdown, "fat") == pytest.approx(21.4, abs=0.2)


def test_a_serving_scale_carries_through_every_macro():
    full_kcal, full = total_nutrition(NGUVU)
    half_kcal, half = total_nutrition([(f, g * 0.5) for f, g in NGUVU])

    assert half_kcal == pytest.approx(full_kcal / 2, abs=0.5)
    for macro in ("carbohydrate", "protein", "fat", "fiber"):
        assert macro_amount(half, macro) == pytest.approx(
            macro_amount(full, macro) / 2, abs=0.1
        )


def test_removing_the_dairy_removes_the_protein_it_carried():
    """The failure this replaces: a dairy-free blend still reporting 30 g."""
    dairy_free = [
        (f, g) for f, g in NGUVU if "dairy" not in (f.allergens or [])
    ]

    _, breakdown = total_nutrition(dairy_free)

    assert macro_amount(breakdown, "protein") < 15.0


def test_an_empty_blend_totals_to_zero_with_the_usual_shape():
    kcal, breakdown = total_nutrition([])

    assert kcal == 0.0
    assert set(breakdown) == {"carbohydrate", "protein", "fat", "fiber"}
    assert all(entry["unit"] == "g" for entry in breakdown.values())


def test_macro_amount_tolerates_a_breakdown_that_is_not_there():
    assert macro_amount(None, "protein") == 0.0
    assert macro_amount({}, "protein") == 0.0


# ── labelling ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "carbs,protein,fat,expected",
    [
        (90.0, 30.0, 21.0, "Carbohydrate"),
        (10.0, 40.0, 5.0, "Protein"),
        (5.0, 10.0, 40.0, "Fat"),
        (0.0, 0.0, 0.0, "Carbohydrate"),
    ],
)
def test_dominant_macro(carbs, protein, fat, expected):
    breakdown = {
        "carbohydrate": {"amount": carbs},
        "protein": {"amount": protein},
        "fat": {"amount": fat},
    }
    assert dominant_macro(breakdown) == expected


def test_a_blend_inherits_every_allergen_its_ingredients_carry():
    assert allergen_union(f for f, _ in NGUVU) == ["dairy", "peanuts"]


def test_allergen_union_of_nothing_is_empty():
    assert allergen_union([]) == []
