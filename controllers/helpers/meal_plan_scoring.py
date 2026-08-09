"""Choosing a food for a slot, by how well it closes the day's remaining gap.

The previous selector was `random.choice`, tilted only by calorie density. This
replaces it with a score whose leading term is the similarity between a food's
macro profile and the macros the day still needs. Once protein is met,
protein-dense foods stop winning; while carbohydrate is short, staples do. That
single term is what makes a generated plan read as deliberate.

Selection samples from the top few by softmax rather than taking the best, so
two users with the same targets do not get identical weeks — but the sampling is
seeded, so the same user asking twice gets the same plan until they ask for a
new one.
"""

import math
from dataclasses import dataclass
from random import Random
from typing import Callable, Dict, List, Optional, Sequence

from schemas.meal_plan_schema import MacroBreakdown
from utils.enums import BodyGoal

# Energy per gram, used to turn a calorie split into gram targets.
KCAL_PER_G = {"protein": 4.0, "carbs": 4.0, "fat": 9.0}

# Share of daily energy per macro, by goal.
MACRO_SPLITS = {
    BodyGoal.WEIGHT_LOSS.name: {"protein": 0.32, "carbs": 0.38, "fat": 0.30},
    BodyGoal.MUSCLE_GAIN.name: {"protein": 0.30, "carbs": 0.45, "fat": 0.25},
    BodyGoal.MAINTENANCE.name: {"protein": 0.25, "carbs": 0.50, "fat": 0.25},
}

# Grams of protein per kg of bodyweight. Used only when body metrics are known;
# a percentage of calories is a poor proxy for a protein requirement, which
# scales with mass rather than with intake.
PROTEIN_G_PER_KG = {
    BodyGoal.WEIGHT_LOSS.name: 1.8,
    BodyGoal.MUSCLE_GAIN.name: 1.9,
    BodyGoal.MAINTENANCE.name: 1.4,
}

DEFAULT_TOP_K = 5
DEFAULT_TEMPERATURE = 0.35


@dataclass(frozen=True)
class ScoreWeights:
    """Relative pull of each term. Tune against real plans."""

    macro_fit: float = 1.0
    goal_fit: float = 0.25
    penalty: float = 0.6
    # Enough that a food someone keeps removing loses to a comparable
    # alternative, not so much that it overrides a clearly better macro fit.
    # Deliberately below macro_fit's range: preference nudges, it does not
    # dictate. An explicit dislike is handled by suppression, not by weight.
    affinity: float = 0.3


def macro_targets(
    daily_calories: float,
    body_goal: str,
    weight_kg: Optional[float] = None,
) -> MacroBreakdown:
    """Gram targets for a day.

    Protein is raised to a bodyweight-derived floor when metrics are available.
    Without them the split alone is used, so a user who has not filled in their
    profile still gets a usable plan rather than an error.
    """
    split = MACRO_SPLITS.get(body_goal) or MACRO_SPLITS[BodyGoal.MAINTENANCE.name]

    protein_g = daily_calories * split["protein"] / KCAL_PER_G["protein"]
    carbs_g = daily_calories * split["carbs"] / KCAL_PER_G["carbs"]
    fat_g = daily_calories * split["fat"] / KCAL_PER_G["fat"]

    if weight_kg:
        floor = weight_kg * (
            PROTEIN_G_PER_KG.get(body_goal) or PROTEIN_G_PER_KG[BodyGoal.MAINTENANCE.name]
        )
        protein_g = max(protein_g, floor)

    return MacroBreakdown(
        protein_g=round(protein_g, 1),
        carbs_g=round(carbs_g, 1),
        fat_g=round(fat_g, 1),
        # Not budgeted from energy — fibre carries little and is a floor, not a
        # share. Roughly 14 g per 1000 kcal, the usual dietary guidance.
        fiber_g=round(daily_calories / 1000 * 14, 1),
    )


def remaining_gap(target: MacroBreakdown, consumed: MacroBreakdown) -> MacroBreakdown:
    """What the day still needs. Never negative — an overshoot is simply met."""
    return MacroBreakdown(
        protein_g=max(0.0, round(target.protein_g - consumed.protein_g, 1)),
        carbs_g=max(0.0, round(target.carbs_g - consumed.carbs_g, 1)),
        fat_g=max(0.0, round(target.fat_g - consumed.fat_g, 1)),
        fiber_g=max(0.0, round(target.fiber_g - consumed.fiber_g, 1)),
    )


def _vector(macros: MacroBreakdown) -> Sequence[float]:
    # Fibre is deliberately excluded: it is a floor rather than a budget, and
    # including it would pull every choice toward vegetables.
    return (macros.protein_g, macros.carbs_g, macros.fat_g)


def macro_fit(food_macros: MacroBreakdown, gap: MacroBreakdown) -> float:
    """Cosine similarity between what a food offers and what the day still needs.

    Returns 0.0 when either side has no magnitude — a food with no macro data,
    or a day whose targets are already met. Scale cancels, so the portion size
    chosen later does not affect the ranking.
    """
    a, b = _vector(food_macros), _vector(gap)

    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))

    if norm_a == 0 or norm_b == 0:
        return 0.0

    dot = sum(x * y for x, y in zip(a, b))
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def goal_fit(calories_per_gram: float, body_goal: str, densest: float) -> float:
    """The old calorie-density tilt, kept but demoted to a minor term.

    Muscle gain leans dense, weight loss leans light, maintenance is neutral.
    """
    if densest <= 0:
        return 0.0

    normalised = max(0.0, min(1.0, calories_per_gram / densest))

    if body_goal == BodyGoal.MUSCLE_GAIN.name:
        return normalised
    if body_goal == BodyGoal.WEIGHT_LOSS.name:
        return 1.0 - normalised
    return 0.0


def score_candidate(
    macro_fit_value: float,
    goal_fit_value: float,
    penalty_value: float = 0.0,
    affinity_value: float = 0.0,
    weights: ScoreWeights = ScoreWeights(),
) -> float:
    """Combine the terms into one comparable number."""
    return (
        weights.macro_fit * macro_fit_value
        + weights.goal_fit * goal_fit_value
        + weights.affinity * affinity_value
        - weights.penalty * penalty_value
    )


def softmax_choice(
    scored: List[tuple],
    rng: Random,
    top_k: int = DEFAULT_TOP_K,
    temperature: float = DEFAULT_TEMPERATURE,
):
    """Pick from the best few, weighted by score.

    Taking the argmax would make every user with the same targets eat the same
    thing; sampling the whole pool would be the randomness this replaces. The
    top-k window plus a low temperature keeps choices good but not identical.

    `scored` is a list of (item, score). Returns None for an empty list.
    """
    if not scored:
        return None

    ranked = sorted(scored, key=lambda pair: pair[1], reverse=True)[: max(1, top_k)]

    if temperature <= 0:
        return ranked[0][0]

    top_score = ranked[0][1]
    # Shift by the max before exponentiating so a large score cannot overflow.
    weights = [math.exp((score - top_score) / temperature) for _, score in ranked]
    total = sum(weights)

    if total <= 0:
        return ranked[0][0]

    threshold = rng.random() * total
    cumulative = 0.0
    for (item, _), weight in zip(ranked, weights):
        cumulative += weight
        if cumulative >= threshold:
            return item

    return ranked[-1][0]


class VarietyTracker:
    """Penalises food that has been used recently.

    Without this the seven days are independent draws, which produces both
    failure modes at once: the same item at lunch and supper, and the same week
    repeated on every day. One recency-weighted number handles both, because
    "used an hour ago" and "used on Monday" differ only in distance.

    Position is a continuous coordinate — day index plus a fraction for the
    meal — so a repeat within a day is penalised far harder than one three days
    later, without needing two separate rules.
    """

    def __init__(self, half_life: float = 2.0) -> None:
        if half_life <= 0:
            raise ValueError("half_life must be positive")
        self.half_life = half_life
        self._uses: dict = {}

    @staticmethod
    def position(day_index: int, meal_index: int, meals_per_day: int = 3) -> float:
        return day_index + (meal_index / meals_per_day)

    def penalty(self, food_id, position: float) -> float:
        """How much this food has been seen lately. 0.0 means not yet used.

        Each prior use contributes 0.5 ** (distance / half_life), so uses decay
        but accumulate — a food eaten three days running is pushed down harder
        than one eaten once.
        """
        prior = self._uses.get(food_id)
        if not prior:
            return 0.0

        return sum(
            0.5 ** (max(0.0, position - used_at) / self.half_life)
            for used_at in prior
        )

    def record(self, food_id, position: float) -> None:
        self._uses.setdefault(food_id, []).append(position)


def seeded_rng(*parts) -> Random:
    """A generator keyed on stable inputs, so a plan can be reproduced.

    Seeding on (user, week) means asking twice returns the same plan; passing a
    changing part — a regeneration counter — returns a different one on demand.
    """
    return Random("|".join(str(part) for part in parts))


# How much each observation moves a food's standing. Removing something is a
# clearer statement than keeping it — a food survives an edit mostly by not
# being noticed — so the negatives outweigh the positive.
SIGNAL_WEIGHTS = {
    "kept": 1.0,
    "removed": -2.0,
    "swapped": -2.0,
    "disliked": -5.0,
}

# Evidence needed before a food's standing approaches its limit. Low enough
# that a couple of removals are felt, high enough that one is not a verdict.
AFFINITY_SATURATION = 4.0


def affinity(signal_counts: Dict[str, int]) -> float:
    """A food's standing with one user, in [-1, 1].

    Zero means no evidence, which is what an unrated food gets — so the model
    works on day one and sharpens as observations accumulate. The tanh keeps
    repeated feedback meaningful without letting one very opinionated user
    drive a food's score to an extreme the other terms cannot balance.
    """
    if not signal_counts:
        return 0.0

    total = sum(
        SIGNAL_WEIGHTS.get(signal, 0.0) * count
        for signal, count in signal_counts.items()
    )
    return math.tanh(total / AFFINITY_SATURATION)


def suppressed_foods(standings: Optional[Dict] = None) -> set:
    """Foods the user has explicitly rejected.

    Inferred signals — kept, removed, swapped — are read as preference and go
    through the affinity term, because the user never asked for anything to be
    banned. An explicit dislike is a different statement: "stop offering me
    this". No weighting makes a soft score reliably mean that, so it is a
    filter instead.
    """
    return {
        str(food_id)
        for food_id, counts in (standings or {}).items()
        if counts.get("disliked", 0) > 0
    }
