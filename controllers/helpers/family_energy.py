"""How much each person in a household should eat, and their share of a meal.

A family plan is one menu built for a reference target — the owner's, when
they are in the household. Everyone else's portion of each food is that
food's grams scaled by ``their target / reference``. Pure, so the numbers are
tested without a database.

Where a target comes from, first match wins:

1. A daily figure entered for the person (``tdee``).
2. Their own profile, for a person with an account. The owner never sees it.
3. Adults: Mifflin-St Jeor from weight, height, age and sex, times the same
   activity multipliers the rest of the app uses. Mifflin rather than the
   Katch-McArdle used for account holders, because it does not need a body
   fat figure nobody knows for their partner.
4. Children 2–17: the estimated calorie needs by age, sex and activity in the
   Dietary Guidelines for Americans 2020–2025 (Appendix 2). Weight-based
   formulas are poor for children, and a table needs nothing the parent
   would have to measure.

Adults' targets move with their body goal and stay inside the safety range
the single-person planner uses. Children's do not: no deficit is prescribed
to a child, and the adult floor of 1,200 kcal would overfeed a toddler.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from controllers.helpers.tdee_calculator import TDEECalculator

ADULT_AGE = 18
MIN_AGE = 2  # Below this, feeding is not a meal plan.
ADULT_FLOOR = 1200.0
ADULT_CEILING = 5000.0
PORTION_STEP_GRAMS = 5.0

# Dietary Guidelines for Americans 2020–2025, Appendix 2: estimated calorie
# needs per day by age, sex and physical activity level
# (sedentary, moderately active, active).
_CHILD_KCAL: Dict[str, Dict[int, tuple]] = {
    "male": {
        2: (1000, 1000, 1000), 3: (1000, 1400, 1400), 4: (1200, 1400, 1600),
        5: (1200, 1400, 1600), 6: (1400, 1600, 1800), 7: (1400, 1600, 1800),
        8: (1400, 1600, 2000), 9: (1600, 1800, 2000), 10: (1600, 1800, 2200),
        11: (1800, 2000, 2200), 12: (1800, 2200, 2400), 13: (2000, 2200, 2600),
        14: (2000, 2400, 2800), 15: (2200, 2600, 3000), 16: (2400, 2800, 3200),
        17: (2400, 2800, 3200),
    },
    "female": {
        2: (1000, 1000, 1000), 3: (1000, 1200, 1400), 4: (1200, 1400, 1400),
        5: (1200, 1400, 1600), 6: (1200, 1400, 1600), 7: (1200, 1600, 1800),
        8: (1400, 1600, 1800), 9: (1400, 1600, 1800), 10: (1400, 1800, 2000),
        11: (1600, 1800, 2000), 12: (1600, 2000, 2200), 13: (1600, 2000, 2200),
        14: (1800, 2000, 2400), 15: (1800, 2000, 2400), 16: (1800, 2000, 2400),
        17: (1800, 2000, 2400),
    },
}

_TABLE_COLUMN = {
    "sedentary": 0,
    "lightly_active": 1,
    "moderately_active": 1,
    "very_active": 2,
    "extra_active": 2,
}


class TargetUnavailable(ValueError):
    """There is not enough about this person to work a target out."""


@dataclass(frozen=True)
class EnergyTarget:
    kcal: float
    # For protein, which scales with bodyweight; None when unknown.
    weight_kg: Optional[float]
    # "entered", "profile", "formula" or "table": what the owner is told.
    source: str


def is_child(age: Optional[int]) -> bool:
    return age is not None and age < ADULT_AGE


def child_kcal(age: int, sex: str, activity_level: str) -> float:
    if age < MIN_AGE:
        raise TargetUnavailable("Meal plans start at two years old.")
    table = _CHILD_KCAL.get((sex or "").lower())
    if table is None:
        raise TargetUnavailable("Choose male or female to estimate a child's needs.")
    column = _TABLE_COLUMN.get(activity_level, 0)
    return float(table[min(age, ADULT_AGE - 1)][column])


def mifflin_st_jeor(weight_kg: float, height_cm: float, age: int, sex: str) -> float:
    base = 10 * weight_kg + 6.25 * height_cm - 5 * age
    return base + 5 if (sex or "").lower() == "male" else base - 161


def adult_tdee(weight_kg, height_cm, age, sex, activity_level) -> float:
    if not (weight_kg and height_cm and age and sex):
        raise TargetUnavailable(
            "Add their weight, height, age and sex, or enter how many calories they need a day."
        )
    multiplier = TDEECalculator.ACTIVITY_MULTIPLIERS.get(activity_level, 1.2)
    return mifflin_st_jeor(weight_kg, height_cm, age, sex) * multiplier


def daily_target(
    *,
    age: Optional[int],
    sex: Optional[str],
    weight_kg: Optional[float],
    height_cm: Optional[float],
    activity_level: str = "sedentary",
    body_goal: str = "MAINTENANCE",
    tdee: Optional[float] = None,
    profile_tdee: Optional[float] = None,
    profile_weight_kg: Optional[float] = None,
) -> EnergyTarget:
    """The person's daily target. Raises TargetUnavailable when it cannot be known."""
    child = is_child(age)

    if tdee:
        base, source, weight = float(tdee), "entered", weight_kg
    elif profile_tdee:
        base, source, weight = float(profile_tdee), "profile", profile_weight_kg
    elif child:
        base, source, weight = child_kcal(age, sex, activity_level), "table", weight_kg
    else:
        base = adult_tdee(weight_kg, height_cm, age, sex, activity_level)
        source, weight = "formula", weight_kg

    if child:
        # Never a deficit for a child, and no adult floor.
        return EnergyTarget(round(base), weight, source)

    adjusted = TDEECalculator.adjust_for_body_goal(base, body_goal or "MAINTENANCE")
    return EnergyTarget(round(min(max(adjusted, ADULT_FLOOR), ADULT_CEILING)), weight, source)


def reference_kcal(targets: Dict[str, EnergyTarget], owner_member_id: Optional[str]) -> float:
    """What the shared menu is built for: the owner's target, else the mean."""
    if owner_member_id and owner_member_id in targets:
        return targets[owner_member_id].kcal
    return round(sum(t.kcal for t in targets.values()) / len(targets))


def _food_dict(food) -> dict:
    return food.model_dump() if hasattr(food, "model_dump") else dict(food)


def portion(grams: float, ratio: float) -> float:
    scaled = round(grams * ratio / PORTION_STEP_GRAMS) * PORTION_STEP_GRAMS
    return max(scaled, PORTION_STEP_GRAMS) if grams > 0 else 0.0


def swap_key(day: str, meal: str, food_id: str, member_id: str) -> tuple:
    return (str(day).lower(), str(meal).lower(), str(food_id), str(member_id))


def with_portions(
    days: Sequence,
    people: Sequence[tuple],
    reference: float,
    swaps: Optional[Dict[tuple, dict]] = None,
) -> List[dict]:
    """``days`` with each food carrying everyone's share of it.

    ``people`` is ``(member_id, name, target_kcal)``. The plan's own grams —
    the reference portion — are left as they are.

    ``swaps`` maps ``swap_key(...)`` to the food that person eats instead:
    ``{food_id, name, image_url, kcal_per_gram}``. Their share keeps its
    energy and is served as that food.
    """
    swaps = swaps or {}
    out = []
    for day in days:
        day = _food_dict(day)
        meals = {}
        for meal_type, foods in (day.get("meal_plan") or {}).items():
            meals[meal_type] = []
            for food in foods or []:
                food = _food_dict(food)
                grams = float(food.get("grams") or 0)
                kcal = float(food.get("total_calories") or 0)
                shares = []
                for member_id, name, target in people:
                    share = {
                        "member_id": member_id,
                        "name": name,
                        "grams": portion(grams, target / reference),
                        "calories": round(kcal * target / reference, 1),
                    }
                    instead = swaps.get(swap_key(day.get("day"), meal_type, food.get("id"), member_id))
                    if instead and instead.get("kcal_per_gram"):
                        share["swap"] = {
                            "food_id": instead["food_id"],
                            "name": instead["name"],
                            "image_url": instead.get("image_url"),
                            "grams": portion(share["calories"] / instead["kcal_per_gram"], 1.0),
                        }
                    shares.append(share)
                food["member_portions"] = shares
                meals[meal_type].append(food)
        out.append({**day, "meal_plan": meals})
    return out
