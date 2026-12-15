import uuid

import pytest

from controllers.helpers.meal_plan_helpers import (
    MIN_VIABLE_FOODS,
    FilterOutcome,
    MealPlanHelpers,
)
from schemas.calorie_schema import FoodRead

filter_foods = MealPlanHelpers.filter_with_diagnostics


def food(name, *, tags=None, allergens=None, conditions=None, reference=100) -> FoodRead:
    return FoodRead(
        food_id=uuid.uuid4(),
        image_url="x",
        name=name,
        macro_nutrient="protein",
        meal_type="lunch or supper",
        reference_portion_grams=reference,
        dietary_tags=tags if tags is not None else [],
        allergens=allergens if allergens is not None else [],
        suitable_for_conditions=conditions if conditions is not None else [],
    )


# ── the schema must actually carry what the filter reads ──────────────────────

def test_food_read_carries_the_dietary_fields():
    """These were passed by callers but absent from the schema, so Pydantic
    dropped them and every food looked untagged to the filter."""
    f = food("Chicken", tags=["gluten_free"], allergens=["dairy"], conditions=["diabetes"])

    assert f.dietary_tags == ["gluten_free"]
    assert f.allergens == ["dairy"]
    assert f.suitable_for_conditions == ["diabetes"]


def test_food_read_carries_the_reference_portion():
    assert food("Ugali", reference=250).reference_portion_grams == 250


@pytest.mark.parametrize("field", ["dietary_tags", "allergens", "suitable_for_conditions"])
def test_null_columns_become_empty_lists(field):
    """The underlying JSON columns are nullable, so NULL arrives as None."""
    f = FoodRead(
        food_id=uuid.uuid4(), image_url="x", name="Rice",
        macro_nutrient="carbohydrate", meal_type="lunch or supper",
        **{field: None},
    )
    assert getattr(f, field) == []


# ── allergens: exclude on a positive match ────────────────────────────────────

def test_allergens_are_actually_enforced():
    foods = [food("Milk", allergens=["dairy"]), food("Rice")]

    outcome = filter_foods([], ["dairy"], [], foods)

    assert [f.name for f in outcome.foods] == ["Rice"]
    assert outcome.excluded_by_allergen == 1


def test_any_declared_allergen_excludes():
    foods = [food("Cake", allergens=["eggs", "wheat"])]

    assert filter_foods([], ["eggs"], [], foods).remaining == 0
    assert filter_foods([], ["wheat"], [], foods).remaining == 0
    assert filter_foods([], ["soy"], [], foods).remaining == 1


# ── restrictions: every declared restriction must be satisfied ────────────────

def test_a_food_satisfying_only_one_restriction_is_excluded():
    """The regression that mattered: `any` let gluten-free chicken through for
    a user who had also declared vegan."""
    chicken = food("Chicken", tags=["gluten_free"])

    outcome = filter_foods(["vegan", "gluten_free"], [], [], [chicken])

    assert outcome.remaining == 0
    assert outcome.excluded_by_restriction == 1


def test_a_food_satisfying_every_restriction_is_kept():
    lentils = food("Lentils", tags=["vegan", "gluten_free"])

    assert filter_foods(["vegan", "gluten_free"], [], [], [lentils]).remaining == 1


@pytest.mark.parametrize(
    "description,declared,tags,expected_kept",
    [
        ("no restrictions declared keeps untagged food", [], [], 1),
        ("single restriction met", ["vegan"], ["vegan"], 1),
        ("single restriction unmet", ["vegan"], ["halal"], 0),
        ("untagged food under a restriction", ["vegan"], [], 0),
        ("superset of tags is fine", ["vegan"], ["vegan", "keto", "halal"], 1),
        ("all three met", ["vegan", "keto", "halal"], ["vegan", "keto", "halal"], 1),
        ("two of three met", ["vegan", "keto", "halal"], ["vegan", "keto"], 0),
    ],
)
def test_restriction_cases(description, declared, tags, expected_kept):
    assert filter_foods(declared, [], [], [food("X", tags=tags)]).remaining == expected_kept, description


# ── medical conditions: must be suitable for every declared condition ─────────

@pytest.mark.parametrize(
    "declared,suitable,expected_kept",
    [
        ([], [], 1),
        (["diabetes"], ["diabetes"], 1),
        (["diabetes"], [], 0),
        (["diabetes", "gout"], ["diabetes"], 0),
        (["diabetes", "gout"], ["diabetes", "gout"], 1),
    ],
)
def test_condition_cases(declared, suitable, expected_kept):
    assert filter_foods([], [], declared, [food("X", conditions=suitable)]).remaining == expected_kept


# ── diagnostics ───────────────────────────────────────────────────────────────

def test_counts_attribute_each_exclusion_to_one_cause():
    foods = [
        food("Milk", allergens=["dairy"]),
        food("Beef", tags=["halal"]),
        food("Cake", conditions=[]),
        food("Lentils", tags=["vegan"], conditions=["diabetes"]),
    ]

    outcome = filter_foods(["vegan"], ["dairy"], ["diabetes"], foods)

    assert outcome.considered == 4
    assert outcome.remaining == 1
    assert outcome.excluded_by_allergen == 1
    assert outcome.excluded_by_restriction == 2  # Beef and Cake both lack "vegan"
    assert outcome.excluded_by_condition == 0


def test_no_requirements_short_circuits_and_keeps_everything():
    foods = [food(f"Food {i}") for i in range(5)]

    outcome = filter_foods([], [], [], foods)

    assert outcome.remaining == 5
    assert outcome.dominant_constraint() is None


@pytest.mark.parametrize(
    "allergen,restriction,condition,expected",
    [
        (5, 1, 1, "allergies"),
        (1, 5, 1, "dietary restrictions"),
        (1, 1, 5, "medical conditions"),
        (0, 0, 0, None),
    ],
)
def test_dominant_constraint_names_the_biggest_cause(allergen, restriction, condition, expected):
    outcome = FilterOutcome(
        foods=[], considered=10,
        excluded_by_allergen=allergen,
        excluded_by_restriction=restriction,
        excluded_by_condition=condition,
    )
    assert outcome.dominant_constraint() == expected


def test_a_collapsed_pool_is_not_viable_and_explains_why():
    foods = [food("Milk", allergens=["dairy"]) for _ in range(20)] + [food("Rice")]

    outcome = filter_foods([], ["dairy"], [], foods)

    assert outcome.remaining == 1
    assert outcome.is_viable is False
    assert "allergies" in outcome.explain()


def test_a_healthy_pool_is_viable():
    foods = [food(f"Food {i}") for i in range(MIN_VIABLE_FOODS)]

    assert filter_foods([], [], [], foods).is_viable is True


def test_explain_never_promises_foods_that_are_not_there():
    empty = FilterOutcome(
        foods=[], considered=10,
        excluded_by_allergen=10, excluded_by_restriction=0, excluded_by_condition=0,
    )
    assert "No foods match" in empty.explain()
