import types
import uuid

import pytest

from controllers.helpers.food_roles import (
    FoodRole,
    Meal,
    group_by_role,
    resolve_role,
    suits_meal,
)


def stub(meal_type="lunch or supper", macro_nutrient="carbohydrate", role=None):
    """A duck-typed stand-in — resolve_role reads by attribute, not by schema."""
    food = types.SimpleNamespace(
        food_id=uuid.uuid4(),
        meal_type=meal_type,
        macro_nutrient=macro_nutrient,
    )
    if role is not None:
        food.role = role
    return food


# ── meal_type decides the categories it genuinely determines ──────────────────

@pytest.mark.parametrize(
    "meal_type,expected",
    [
        ("fruit", FoodRole.FRUIT),
        ("beverage", FoodRole.BEVERAGE),
        ("side dish", FoodRole.SIDE),
    ],
)
def test_meal_type_wins_for_its_own_categories(meal_type, expected):
    # macro_nutrient says protein, but a beverage is a beverage.
    assert resolve_role(stub(meal_type=meal_type, macro_nutrient="protein")) is expected


# ── macro_nutrient decides main dishes ────────────────────────────────────────

@pytest.mark.parametrize(
    "macro,expected",
    [
        ("protein", FoodRole.PROTEIN),
        ("carbohydrate", FoodRole.STAPLE),
        ("carbs", FoodRole.STAPLE),
        ("carb", FoodRole.STAPLE),
        ("fiber", FoodRole.VEGETABLE),
        ("fibre", FoodRole.VEGETABLE),
        ("vegetable", FoodRole.VEGETABLE),
        ("fat", FoodRole.SIDE),
    ],
)
def test_macro_nutrient_decides_main_dishes(macro, expected):
    assert resolve_role(stub(macro_nutrient=macro)) is expected


@pytest.mark.parametrize("macro", ["Protein", "PROTEIN", " protein ", "pRoTeIn"])
def test_matching_is_case_and_space_insensitive(macro):
    """food_controller writes 'protein' while service_size_helper keys on
    'Protein' — the codebase disagrees with itself, so match loosely."""
    assert resolve_role(stub(macro_nutrient=macro)) is FoodRole.PROTEIN


# ── fallbacks: nothing is dropped for missing data ────────────────────────────

@pytest.mark.parametrize("macro", [None, "", "unknown", "micronutrient"])
def test_unrecognised_main_dishes_fall_back_to_staple(macro):
    """A staple slot is required, so an unusable macro value must still compete
    rather than leaving the food unusable."""
    assert resolve_role(stub(macro_nutrient=macro)) is FoodRole.STAPLE


def test_an_explicit_role_wins():
    """foods.role does not exist yet; when it lands it should take precedence."""
    assert resolve_role(stub(macro_nutrient="carbohydrate", role="protein")) is FoodRole.PROTEIN


def test_an_unknown_explicit_role_falls_through_to_derivation():
    assert resolve_role(stub(macro_nutrient="protein", role="nonsense")) is FoodRole.PROTEIN


def test_an_enum_valued_meal_type_is_handled():
    """meal_type arrives as an Enum from the ORM and a string from the schema."""
    enum_like = types.SimpleNamespace(value="beverage")
    assert resolve_role(stub(meal_type=enum_like)) is FoodRole.BEVERAGE


# ── meal suitability ──────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "meal_type,meal,expected",
    [
        ("breakfast or snack", Meal.BREAKFAST, True),
        ("breakfast or snack", Meal.LUNCH, False),
        ("lunch or supper", Meal.LUNCH, True),
        ("lunch or supper", Meal.SUPPER, True),
        ("lunch or supper", Meal.BREAKFAST, False),
        ("beverage", Meal.BREAKFAST, True),
        ("beverage", Meal.LUNCH, True),
        ("fruit", Meal.BREAKFAST, True),
        ("fruit", Meal.SUPPER, False),
        ("side dish", Meal.SUPPER, True),
        ("side dish", Meal.BREAKFAST, False),
    ],
)
def test_meal_suitability(meal_type, meal, expected):
    assert suits_meal(stub(meal_type=meal_type), meal) is expected


def test_grouping_buckets_only_what_suits_the_meal():
    foods = [
        stub(meal_type="lunch or supper", macro_nutrient="protein"),
        stub(meal_type="lunch or supper", macro_nutrient="carbohydrate"),
        stub(meal_type="breakfast or snack", macro_nutrient="carbohydrate"),
        stub(meal_type="beverage"),
    ]

    lunch = group_by_role(foods, Meal.LUNCH)

    assert len(lunch[FoodRole.PROTEIN]) == 1
    assert len(lunch[FoodRole.STAPLE]) == 1  # the breakfast staple is excluded
    assert len(lunch[FoodRole.BEVERAGE]) == 1


def test_grouping_always_returns_every_role_key():
    """Callers index by role directly, so a missing key would be a KeyError."""
    grouped = group_by_role([], Meal.LUNCH)

    assert set(grouped) == set(FoodRole)
    assert all(bucket == [] for bucket in grouped.values())
