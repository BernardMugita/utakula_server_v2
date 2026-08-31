"""Totalling a blend from the ingredients actually going into the glass.

A blend carries a cached `calories` row for the recipe as authored, but what
an athlete is handed is rarely that recipe: the serving is scaled to their
body weight, and an allergen swap may have taken the groundnuts out and put
milk powder in. Reading the cached total in either case reports a drink nobody
made. Everything here totals from the ingredient list in hand instead, so the
number the athlete sees is the number they drink.
"""

from typing import Dict, Iterable, List, Optional, Tuple

# Atwater factors, matching the seed scripts. Fibre is carried at 2 kcal/g
# because the library already stores it that way; it is counted inside the
# carbohydrate figure by the source data, so it is reported but not re-added.
PER_GRAM = {"carbohydrate": 4.0, "protein": 4.0, "fat": 9.0, "fiber": 2.0}

MACROS = ("carbohydrate", "protein", "fat", "fiber")


def empty_breakdown() -> Dict[str, Dict[str, object]]:
    return {
        macro: {"amount": 0.0, "calories": 0.0, "unit": "g"} for macro in MACROS
    }


def scale_food_macros(food, grams: float) -> Tuple[float, Dict[str, float]]:
    """Macros and calories contributed by `grams` of a single food.

    Nutrition in the library is stored against `reference_portion_grams`, not
    per 100 g, so the ratio has to come off the food's own reference.
    """
    calories = getattr(food, "calories", None)
    if calories is None or not calories.breakdown:
        return 0.0, {macro: 0.0 for macro in MACROS}

    reference = food.reference_portion_grams or 100
    ratio = grams / reference if reference else 0.0

    breakdown = calories.breakdown
    amounts = {
        macro: (breakdown.get(macro, {}).get("amount", 0.0) or 0.0) * ratio
        for macro in MACROS
    }
    return (calories.total or 0.0) * ratio, amounts


def total_nutrition(
    items: Iterable[Tuple[object, float]],
) -> Tuple[float, Dict[str, Dict[str, object]]]:
    """Sum (food, grams) pairs into a calorie total and a macro breakdown.

    The breakdown matches the shape stored on `CalorieModel.breakdown`, so a
    computed total and a cached one are interchangeable to callers.
    """
    totals = {macro: 0.0 for macro in MACROS}
    kcal = 0.0

    for food, grams in items:
        food_kcal, amounts = scale_food_macros(food, grams)
        kcal += food_kcal
        for macro in MACROS:
            totals[macro] += amounts[macro]

    breakdown = {
        macro: {
            "amount": round(totals[macro], 1),
            "calories": round(totals[macro] * PER_GRAM[macro], 1),
            "unit": "g",
        }
        for macro in MACROS
    }

    return round(kcal, 1), breakdown


def macro_amount(breakdown: Optional[dict], macro: str) -> float:
    """Read one macro out of a breakdown, tolerating missing keys."""
    if not breakdown:
        return 0.0
    return float(breakdown.get(macro, {}).get("amount", 0.0) or 0.0)


def dominant_macro(breakdown: Dict[str, Dict[str, object]]) -> str:
    """Which macro a blend leads with, for `FoodModel.macro_nutrient`."""
    carbs = macro_amount(breakdown, "carbohydrate")
    protein = macro_amount(breakdown, "protein")
    fat = macro_amount(breakdown, "fat")

    if carbs >= protein and carbs >= fat:
        return "Carbohydrate"
    return "Protein" if protein >= fat else "Fat"


def allergen_union(foods: Iterable[object]) -> List[str]:
    """Every allergen carried by any ingredient, deduplicated and sorted."""
    found = set()
    for food in foods:
        if getattr(food, "allergens", None):
            found.update(food.allergens)
    return sorted(found)
