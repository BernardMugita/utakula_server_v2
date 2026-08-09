import uuid

import pytest

from controllers.helpers.meal_plan_helpers import MealPlanHelpers
from schemas.calorie_schema import BreakdownSchema, CalorieRead, FoodRead, NutrientBreakdown

helpers = MealPlanHelpers


def nutrient(amount):
    return NutrientBreakdown(amount=amount, calories=amount * 4, unit="g")


def food(total_calories, reference, *, breakdown=None, name="Ugali") -> FoodRead:
    return FoodRead(
        food_id=uuid.uuid4(),
        image_url="x",
        name=name,
        macro_nutrient="carbohydrate",
        meal_type="lunch or supper",
        reference_portion_grams=reference,
        calories=CalorieRead(
            calorie_id=str(uuid.uuid4()),
            food_id=str(uuid.uuid4()),
            total=total_calories,
            breakdown=breakdown
            or BreakdownSchema(
                carbohydrate=nutrient(20),
                protein=nutrient(5),
                fat=nutrient(2),
                fiber=nutrient(1),
            ),
        ),
    )


# ── density ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "total,reference,expected_per_100g",
    [
        (150, 100, 150.0),   # already per 100 g
        (300, 200, 150.0),   # quoted per 200 g — the case that was wrong
        (75, 50, 150.0),     # quoted per 50 g
        (400, 250, 160.0),
    ],
)
def test_calories_per_100g_normalises_the_reference_portion(total, reference, expected_per_100g):
    assert helpers.calories_per_100g(food(total, reference)) == expected_per_100g


def test_energy_for_a_portion_scales_from_the_reference():
    # 300 kcal per 200 g = 1.5 kcal/g
    assert helpers.calories_for_grams(food(300, 200), 400) == 600.0
    assert helpers.calories_for_grams(food(300, 200), 100) == 150.0


@pytest.mark.parametrize("reference", [None, 0])
def test_a_missing_reference_portion_falls_back_to_100(reference):
    f = food(150, 100)
    f.reference_portion_grams = reference
    assert helpers.reference_portion_of(f) == 100.0


def test_zero_calorie_food_has_zero_density():
    assert helpers.calories_per_gram(food(0, 100)) == 0.0


# ── portion sizing: the actual regression ─────────────────────────────────────

def test_portion_sizing_respects_a_non_100g_reference():
    """A food quoted per 200 g used to be treated as though quoted per 100 g,
    so the computed portion came out at half the calories asked for."""
    quoted_per_200g = food(300, 200)  # 1.5 kcal/g

    grams = helpers._calculate_grams_for_calories(
        quoted_per_200g, target_calories=600, min_grams=0, max_grams=10_000
    )

    assert grams == 400.0
    assert helpers.calories_for_grams(quoted_per_200g, grams) == 600.0


@pytest.mark.parametrize(
    "description,total,reference,target,min_g,max_g,expected",
    [
        ("exact fit inside the band", 150, 100, 300, 0, 1000, 200.0),
        ("clamped by the maximum", 150, 100, 3000, 0, 250, 250.0),
        ("clamped by the minimum", 150, 100, 15, 100, 250, 100.0),
        ("zero-calorie food falls back to the minimum", 0, 100, 500, 80, 250, 80.0),
    ],
)
def test_grams_are_clamped_to_the_band(description, total, reference, target, min_g, max_g, expected):
    grams = helpers._calculate_grams_for_calories(
        food(total, reference), target, min_g, max_g
    )
    assert grams == expected, description


# ── macros ────────────────────────────────────────────────────────────────────

def test_macros_scale_from_the_reference_portion():
    macros = helpers._calculate_macros_for_portion(food(300, 200), grams=400)

    # 400 g is 2x the 200 g reference
    assert macros.protein_g == 10.0
    assert macros.carbs_g == 40.0
    assert macros.fat_g == 4.0
    assert macros.fiber_g == 2.0


def test_an_incomplete_breakdown_does_not_crash():
    """Every nutrient in BreakdownSchema is optional, so a partially populated
    food would otherwise raise AttributeError mid-generation."""
    partial = food(150, 100, breakdown=BreakdownSchema(protein=nutrient(10)))

    macros = helpers._calculate_macros_for_portion(partial, grams=100)

    assert macros.protein_g == 10.0
    assert macros.carbs_g == 0.0
    assert macros.fat_g == 0.0
    assert macros.fiber_g == 0.0


# ── the two code paths must agree ─────────────────────────────────────────────

@pytest.mark.parametrize("reference", [50, 100, 175, 200, 250])
def test_suggested_and_saved_plans_report_the_same_energy(reference):
    """_hydrate_meal_plan recomputes calories from the foods table when a plan is
    read back. If the generator disagreed, a plan changed its numbers on save."""
    f = food(300, reference)
    grams = 137.0

    suggested = helpers._create_selected_food(f, grams)

    # The formula used by MealPlanController._hydrate_meal_plan
    hydrated_total = round((f.calories.total / f.reference_portion_grams) * grams, 2)
    hydrated_per_100g = round(f.calories.total / f.reference_portion_grams * 100, 2)

    assert suggested.total_calories == pytest.approx(hydrated_total, abs=0.1)
    assert suggested.calories_per_100g == pytest.approx(hydrated_per_100g, abs=0.01)


def test_selected_food_reports_per_100g_not_per_reference():
    """The field is named calories_per_100g and used to hold the per-reference
    figure, so the app displayed the wrong density."""
    selected = helpers._create_selected_food(food(300, 200), grams=100)

    assert selected.calories_per_100g == 150.0
    assert selected.total_calories == 150.0
