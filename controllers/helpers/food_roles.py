"""What part of a plate a food plays.

Meal composition needs to know that ugali is a staple and tilapia is a protein,
which is not something `meal_type` alone can say — it only distinguishes
breakfast from lunch, fruit, beverage and side. Without this the generator drew
one or two items from a single flat bucket, so a plate could come back as two
starches and no protein.

`foods.role` does not exist yet — adding a column to an existing table needs
migration tooling the project has not landed. So the role is resolved rather
than stored: an explicit `role` attribute wins when it appears, otherwise it is
derived from `meal_type` and `macro_nutrient`. Nothing is ever dropped for
missing data; an unrecognised main dish is treated as a staple so it still
competes.
"""

from enum import Enum
from typing import Dict, Iterable, List


class FoodRole(str, Enum):
    STAPLE = "staple"
    PROTEIN = "protein"
    VEGETABLE = "vegetable"
    FRUIT = "fruit"
    BEVERAGE = "beverage"
    SIDE = "side"


class Meal(str, Enum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    SUPPER = "supper"


# meal_type is a NOT NULL enum, so every food lands in exactly one of these.
_MEAL_TYPE_ROLES = {
    "fruit": FoodRole.FRUIT,
    "beverage": FoodRole.BEVERAGE,
    "side dish": FoodRole.SIDE,
}

# Case varies across the codebase — food_controller writes "protein" while
# service_size_helper keys on "Protein" — so match on a lowered value.
_MACRO_ROLES = {
    "protein": FoodRole.PROTEIN,
    "carbohydrate": FoodRole.STAPLE,
    "carbohydrates": FoodRole.STAPLE,
    "carb": FoodRole.STAPLE,
    "carbs": FoodRole.STAPLE,
    "fiber": FoodRole.VEGETABLE,
    "fibre": FoodRole.VEGETABLE,
    "vegetable": FoodRole.VEGETABLE,
    "fat": FoodRole.SIDE,
}

# Which meal_types may appear in which meal. Beverages and fruit travel with
# any meal; a main dish belongs to its own sitting.
_MEAL_SUITABILITY = {
    Meal.BREAKFAST: ("breakfast or snack", "fruit", "beverage"),
    Meal.LUNCH: ("lunch or supper", "side dish", "beverage", "fruit"),
    Meal.SUPPER: ("lunch or supper", "side dish", "beverage"),
}


def _text(value) -> str:
    """meal_type may arrive as an Enum or a plain string depending on the path."""
    if value is None:
        return ""
    return str(getattr(value, "value", value)).strip().lower()


def resolve_role(food) -> FoodRole:
    """The role a food plays on a plate.

    Order of preference: an explicit role, then meal_type for the categories it
    genuinely determines, then macro_nutrient, then a staple fallback so a food
    with unusable metadata still competes for a slot instead of vanishing.
    """
    explicit = _text(getattr(food, "role", None))
    if explicit:
        try:
            return FoodRole(explicit)
        except ValueError:
            pass  # An unknown value should not veto the derivation below.

    meal_type = _text(getattr(food, "meal_type", None))
    if meal_type in _MEAL_TYPE_ROLES:
        return _MEAL_TYPE_ROLES[meal_type]

    macro = _text(getattr(food, "macro_nutrient", None))
    if macro in _MACRO_ROLES:
        return _MACRO_ROLES[macro]

    return FoodRole.STAPLE


def suits_meal(food, meal: Meal) -> bool:
    """Whether a food belongs at this sitting, by its meal_type."""
    return _text(getattr(food, "meal_type", None)) in _MEAL_SUITABILITY[meal]


def group_by_role(foods: Iterable, meal: Meal) -> Dict[FoodRole, List]:
    """Bucket the foods that suit a meal by the role they play in it."""
    grouped: Dict[FoodRole, List] = {role: [] for role in FoodRole}

    for food in foods:
        if suits_meal(food, meal):
            grouped[resolve_role(food)].append(food)

    return grouped
