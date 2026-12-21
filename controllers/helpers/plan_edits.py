"""Changing part of a saved week: some of its days, or one dish.

Works on weeks as the app exchanges them, a list of days. Saving is the meal
plan controller's job.
"""

from typing import Optional

from controllers.helpers.dietary_needs import DietaryNeeds
from models.food_model import FoodModel

MEALS = ("breakfast", "lunch", "supper")
MACROS = {"protein_g": "protein", "carbs_g": "carbohydrate", "fat_g": "fat", "fiber_g": "fiber"}

# A swap keeps the energy of the dish it replaces, within what fits on a plate.
MIN_GRAMS, MAX_GRAMS = 30.0, 500.0


class CannotEdit(Exception):
    """Why not, in words for the user."""


def with_days(week: list[dict], new_days: list[dict]) -> list[dict]:
    """``week`` with the days in ``new_days`` replaced and the others kept."""
    return list({**{d["day"]: d for d in week}, **{d["day"]: d for d in new_days}}.values())


def _kcal_per_gram(food: FoodModel) -> float:
    return food.calories.total / (food.reference_portion_grams or 100) if food.calories else 0.0


def check_swap(food: Optional[FoodModel], needs: DietaryNeeds) -> None:
    if food is None:
        raise CannotEdit("That food is not in the library.")
    if not food.is_plannable or food.role == "blend":
        raise CannotEdit(f"{food.name} is not something a meal plan can serve.")
    if not _kcal_per_gram(food):
        raise CannotEdit(f"There are no calorie figures for {food.name}, so it cannot be portioned.")
    clash = sorted(set(needs.allergies) & set(food.allergens or []))
    if clash:
        raise CannotEdit(f"{food.name} contains {', '.join(clash)}, which this person is allergic to.")


def swap(week: list[dict], day: str, meal: str, food_id: str, food: FoodModel) -> tuple[list[dict], dict, dict]:
    """The week with one dish replaced, the dish that left, and the one that came."""
    target = next((d for d in week if d["day"] == day), None)
    if target is None:
        raise CannotEdit(f"There is nothing planned for {day}.")
    dishes = target["meal_plan"].get(meal) or []
    old = next((dish for dish in dishes if dish["id"] == food_id), None)
    if old is None:
        raise CannotEdit(f"That food is not in {day}'s {meal}.")
    if any(dish["id"] == food.id for dish in dishes):
        raise CannotEdit(f"{food.name} is already in {day}'s {meal}.")

    per_gram = _kcal_per_gram(food)
    grams = round(min(max(old["total_calories"] / per_gram, MIN_GRAMS), MAX_GRAMS), 1)
    reference = food.reference_portion_grams or 100
    breakdown = food.calories.breakdown or {}
    new = {
        "id": food.id,
        "name": food.name,
        "image_url": food.image_url or "",
        "grams": grams,
        "servings": round(grams / reference, 1),
        "calories_per_100g": round(per_gram * 100, 2),
        "total_calories": round(per_gram * grams, 2),
        "macros": {
            key: round(((breakdown.get(name) or {}).get("amount") or 0) * grams / reference, 2)
            for key, name in MACROS.items()
        },
    }

    meals = {**target["meal_plan"], meal: [new if dish is old else dish for dish in dishes]}
    everything = [dish for name in MEALS for dish in meals.get(name) or []]
    changed = {
        **target,
        "meal_plan": meals,
        "total_calories": round(sum(dish["total_calories"] for dish in everything), 1),
        "total_macros": {
            key: round(sum((dish.get("macros") or {}).get(key, 0) for dish in everything), 2)
            for key in MACROS
        },
    }
    return [changed if d is target else d for d in week], old, new
