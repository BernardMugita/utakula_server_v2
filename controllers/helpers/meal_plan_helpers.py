# controllers/helpers/meal_plan_helpers.py
import logging
import random
from dataclasses import dataclass
from random import Random
from typing import List, Dict, Optional, Sequence, Tuple
from sqlalchemy.orm import Session
from models.food_model import FoodModel
from schemas.calorie_schema import FoodRead
from schemas.meal_plan_schema import SelectedFood, MacroBreakdown
from utils.enums import BodyGoal
from controllers.helpers.service_size_helper import ServingSizeHelper
from controllers.helpers.food_roles import FoodRole, Meal, group_by_role, resolve_role, suits_meal
from controllers.helpers.pantry_ledger import (
    MIN_USABLE_GRAMS,
    PantryLedger,
    Shortfall,
    waste_penalty,
)
from controllers.helpers.meal_plan_scoring import (
    affinity,
    suppressed_foods,
    goal_fit,
    macro_fit,
    macro_targets,
    remaining_gap,
    score_candidate,
    seeded_rng,
    softmax_choice,
    VarietyTracker,
)

logger = logging.getLogger(__name__)

# Below this, a week is drawn from too few foods to be meaningful — the same
# items repeat across every day and the result reads as random rather than
# restricted. A starting point to tune against real libraries, not a settled
# value.
MIN_VIABLE_FOODS = 8


def _plural(word: str, count: int) -> str:
    """Enough English for the three words this has to say.

    A bare "s" gives "3 lunchs", which is the sort of thing that makes a user
    trust the number next to it slightly less.
    """
    if count == 1:
        return word
    return f"{word}es" if word.endswith(("ch", "sh", "s", "x", "z")) else f"{word}s"


@dataclass(frozen=True)
class FilterOutcome:
    """What survived filtering, and which requirement removed the rest."""

    foods: List[FoodRead]
    considered: int
    excluded_by_allergen: int
    excluded_by_restriction: int
    excluded_by_condition: int
    # Base ingredients — flour, dry rice, cooking oil. Counted apart from the
    # dietary exclusions because they are not the user's doing, and blaming
    # their allergies for a pool that flour was never in would be a lie.
    excluded_as_ingredient: int = 0

    @property
    def remaining(self) -> int:
        return len(self.foods)

    @property
    def is_viable(self) -> bool:
        return self.remaining >= MIN_VIABLE_FOODS

    def dominant_constraint(self) -> Optional[str]:
        """Which requirement removed the most foods, if any did."""
        counts = {
            "allergies": self.excluded_by_allergen,
            "dietary restrictions": self.excluded_by_restriction,
            "medical conditions": self.excluded_by_condition,
        }
        name, count = max(counts.items(), key=lambda item: item[1])
        return name if count > 0 else None

    def summary(self) -> str:
        """One line for the log."""
        return (
            f"{self.remaining}/{self.considered} foods remain "
            f"(ingredients -{self.excluded_as_ingredient}, "
            f"allergens -{self.excluded_by_allergen}, "
            f"restrictions -{self.excluded_by_restriction}, "
            f"conditions -{self.excluded_by_condition})"
        )

    def explain(self) -> str:
        """A message the user can act on, naming the constraint that bit hardest."""
        if self.remaining == 0:
            base = "No foods match your dietary requirements."
        else:
            base = (
                f"Only {self.remaining} foods match your dietary requirements — "
                "too few to build a varied week."
            )

        constraint = self.dominant_constraint()
        if constraint:
            return (
                f"{base} Your {constraint} ruled out the most options. "
                "Try relaxing them, or let us know which foods to add."
            )
        return f"{base} Try adjusting your preferences."


# The gram bands express a *preferred* portion. Reconciliation may go outside
# them to reach a calorie target, but never outside these absolute limits — a
# 5 g serving of ugali is not a meal, and a 900 g one is not a portion.
ABSOLUTE_MIN_GRAMS = 30.0
ABSOLUTE_MAX_GRAMS = 600.0

# How far a day may sit from its calorie target before reconciliation gives up.
CALORIE_TOLERANCE = 0.10


@dataclass(frozen=True)
class Slot:
    """One position on a plate.

    `share` is the fraction of the meal's calorie budget this slot aims for, and
    `band` picks which of the goal's gram ranges bounds the portion. A slot that
    cannot be filled is skipped rather than substituted, so a library with no
    vegetables yields a plate without one rather than a second starch.

    `elastic` marks the slots reconciliation may resize. Protein is deliberately
    fixed: it is the target the macro split works hardest to hit, so shrinking it
    to fix a calorie overshoot would undo the thing that makes the plan correct.
    Fruit and beverages are fixed because a portion of them is a portion — you
    do not drink 40% of a cup of tea to balance a day.
    """

    role: FoodRole
    required: bool = False
    share: float = 0.0
    band: str = "main"
    elastic: bool = True
    # Protein slots are sized against the day's protein target rather than a
    # share of its calories. Sizing them by calories left the bodyweight-derived
    # floor decorative: it steered which food was chosen but never how much of
    # it, so a 100 kg user and a 55 kg user were served the same portion.
    size_by: str = "calories"


# A meal is a composition, not a count. Requiring a protein at lunch and supper
# is what stops the "two starches and no protein" plate that the old generator
# produced by drawing twice from one flat bucket.
MEAL_TEMPLATES = {
    Meal.BREAKFAST: (
        Slot(FoodRole.STAPLE, required=True, share=0.55, band="main"),
        Slot(FoodRole.PROTEIN, share=0.30, band="main", elastic=False, size_by="protein"),
        Slot(FoodRole.FRUIT, share=0.10, band="side", elastic=False),
        Slot(FoodRole.BEVERAGE, share=0.05, band="side", elastic=False),
    ),
    Meal.LUNCH: (
        Slot(FoodRole.STAPLE, required=True, share=0.45, band="main"),
        Slot(FoodRole.PROTEIN, required=True, share=0.35, band="main", elastic=False, size_by="protein"),
        Slot(FoodRole.VEGETABLE, share=0.15, band="side"),
        Slot(FoodRole.SIDE, share=0.05, band="side"),
    ),
    Meal.SUPPER: (
        Slot(FoodRole.STAPLE, required=True, share=0.45, band="main"),
        Slot(FoodRole.PROTEIN, required=True, share=0.35, band="main", elastic=False, size_by="protein"),
        Slot(FoodRole.VEGETABLE, share=0.20, band="side"),
    ),
}


@dataclass
class Placement:
    """A chosen food with the slot that chose it, before serialisation.

    Reconciliation needs the slot (to know whether it may resize) and the food
    (to recompute calories and macros at a new weight), neither of which the
    SelectedFood response object carries.
    """

    food: FoodRead
    slot: Slot
    selected: SelectedFood

    def resize(self, grams: float) -> None:
        self.selected = MealPlanHelpers._create_selected_food(self.food, grams)


@dataclass
class PantryPlanResult:
    """A week built from home stock, and what stock could not cover.

    Partial coverage is a result, not a failure: when the pantry runs out the
    useful answer is what it did cover plus a list of what to buy, not a week
    padded with food the user does not own.

    Coverage is counted in meals rather than days. A pantry with no breakfast
    staples still produces fourteen good lunches and suppers, and calling that
    "no days covered" is technically true and practically useless.
    """

    days: List[Dict]
    shortfalls: List[Shortfall]
    shopping_list: List[Dict]

    @property
    def meals_total(self) -> int:
        return len(self.days) * len(Meal)

    @property
    def meals_covered(self) -> int:
        missed = {(s.day, s.meal) for s in self.shortfalls}
        return sum(
            1
            for day in self.days
            for meal in Meal
            if (day["day"], meal.value) not in missed
        )

    @property
    def days_covered(self) -> int:
        """Days where every required slot was filled."""
        missed = {s.day for s in self.shortfalls}
        return sum(1 for day in self.days if day["day"] not in missed)

    @property
    def fully_covered(self) -> bool:
        return not self.shortfalls

    def uncovered_meals(self) -> List[str]:
        """Which sittings fell short, in the order they occur."""
        affected = {s.meal for s in self.shortfalls}
        return [meal.value for meal in Meal if meal.value in affected]

    def short_sittings(self) -> Dict[str, int]:
        """How many of each sitting fell short, in the order they occur.

        Counted per sitting rather than per shortfall: a supper missing both a
        staple and a protein is one supper to shop for, not two.
        """
        missed = {(s.day, s.meal) for s in self.shortfalls}
        counts = {
            meal.value: sum(1 for _, m in missed if m == meal.value)
            for meal in Meal
        }
        return {meal: n for meal, n in counts.items() if n}

    def summary(self) -> str:
        """One honest sentence about how far the stock goes.

        This used to say "your stock covers lunch and supper, the shopping list
        fills in breakfast", which was wrong twice over. Breakfast short on two
        days out of seven was reported as breakfast not covered at all. And the
        shopping list does not fill anything in — it is a list of what to go and
        buy, and promising that the plan completes itself is exactly the sort of
        thing someone finds out at supper time.
        """
        if self.fully_covered:
            return "Your stock covers the whole week."

        if self.meals_covered == 0:
            return "There is not enough in your stock to build a meal yet."

        short = [
            f"{count} {_plural(meal, count)}"
            for meal, count in self.short_sittings().items()
        ]
        gaps = (
            " and ".join(short) if len(short) < 3
            else f"{', '.join(short[:-1])} and {short[-1]}"
        )

        return (
            f"Your stock covers {self.meals_covered} of {self.meals_total} meals. "
            f"The {gaps} still to cover are on the shopping list."
        )


class MealPlanHelpers:

    # Calorie distribution percentages by body goal
    CALORIE_DISTRIBUTION = {
        BodyGoal.WEIGHT_LOSS.name: {
            "breakfast": 0.30, 
            "lunch": 0.35,    
            "supper": 0.30,    
            "snacks": 0.05,
        },
        BodyGoal.MUSCLE_GAIN.name: {
            "breakfast": 0.25,
            "lunch": 0.35,
            "supper": 0.30,
            "snacks": 0.10,
        },
        BodyGoal.MAINTENANCE.name: {
            "breakfast": 0.30,
            "lunch": 0.35,
            "supper": 0.30,
            "snacks": 0.05,
        }
    }
    
    # Grams ranges by body goal (for main items)
    GRAMS_RANGES = {
        BodyGoal.WEIGHT_LOSS.name: {
            "main_min_grams": 100, 
            "main_max_grams": 200,
            "side_min_grams": 80,
            "side_max_grams": 100,
        },
        BodyGoal.MUSCLE_GAIN.name: {
            "main_min_grams": 200,
            "main_max_grams": 400,
            "side_min_grams": 100,
            "side_max_grams": 200,
        },
        BodyGoal.MAINTENANCE.name: {
            "main_min_grams": 150,
            "main_max_grams": 300,
            "side_min_grams": 80,
            "side_max_grams": 150,
        }
    }
    
    @staticmethod
    def filter_with_diagnostics(
        dietary_restrictions: List[str],
        allergies: List[str],
        medical_conditions: List[str],
        food_list: List[FoodRead]
    ) -> FilterOutcome:
        """Turn a library into a candidate pool, recording what removed what.

        Base ingredients go first and unconditionally. They are foods so they
        can be bought and kept in a pantry, but a plate of wheat flour is not a
        meal, and counting them towards viability is worse than merely
        cosmetic: a user whose restrictions leave six real foods and four
        ingredients reads as viable and is served a week drawn from six.

        The dietary counts matter as much as the result. A user declaring
        several restrictions against a sparsely tagged library can see the pool
        collapse to a handful of foods, and a week generated from those few
        reads as random rather than restrictive. Callers should check
        `is_viable` and report `explain()` instead of generating from whatever
        survived.
        """
        considered = len(food_list)
        food_list = [food for food in food_list if food.is_plannable]
        as_ingredient = considered - len(food_list)

        if not (dietary_restrictions or allergies or medical_conditions):
            logger.info("No dietary requirements, returning all servable foods")
            return FilterOutcome(
                foods=list(food_list),
                considered=considered,
                excluded_by_allergen=0,
                excluded_by_restriction=0,
                excluded_by_condition=0,
                excluded_as_ingredient=as_ingredient,
            )

        logger.info(
            "Filtering %d foods — restrictions: %s, allergies: %s, conditions: %s",
            len(food_list), dietary_restrictions, allergies, medical_conditions
        )

        kept: List[FoodRead] = []
        by_allergen = by_restriction = by_condition = 0

        for food in food_list:
            # `or []` rather than a getattr default: these are nullable JSON
            # columns, so an existing row can hold NULL, and `x in None` raises.
            allergens = getattr(food, 'allergens', None) or []
            tags = getattr(food, 'dietary_tags', None) or []
            suitable = getattr(food, 'suitable_for_conditions', None) or []

            if allergies and any(allergen in allergens for allergen in allergies):
                by_allergen += 1
                continue

            # Every declared restriction must be satisfied. This was `any`,
            # which let a food carrying one tag through the whole set — a user
            # declaring vegan and gluten_free could be shown gluten-free chicken.
            if dietary_restrictions and not all(pref in tags for pref in dietary_restrictions):
                by_restriction += 1
                continue

            if medical_conditions and not all(cond in suitable for cond in medical_conditions):
                by_condition += 1
                continue

            kept.append(food)

        outcome = FilterOutcome(
            foods=kept,
            considered=considered,
            excluded_by_allergen=by_allergen,
            excluded_by_restriction=by_restriction,
            excluded_by_condition=by_condition,
            excluded_as_ingredient=as_ingredient,
        )

        logger.info("Dietary filtering: %s", outcome.summary())
        return outcome

    @staticmethod
    async def filter_by_dietary_requirements(
        db: Session,
        dietary_restrictions: List[str],
        allergies: List[str],
        medical_conditions: List[str],
        food_list: List[FoodRead]
    ) -> List[FoodRead]:
        """Backwards-compatible wrapper returning only the surviving foods."""
        return MealPlanHelpers.filter_with_diagnostics(
            dietary_restrictions, allergies, medical_conditions, food_list
        ).foods
    
    @staticmethod
    def _categorize_foods(food_list: List[FoodRead]) -> Dict[str, List[FoodRead]]:
        """Categorize foods by meal type for easier selection."""
        categories = {
            "breakfast": [],
            "lunch_supper": [],
            "fruits": [],
            "beverages": [],
            "side_dishes": []
        }
        
        for food in food_list:
            meal_type = food.meal_type.lower()
            
            if "breakfast" in meal_type or "snack" in meal_type:
                categories["breakfast"].append(food)
            if "lunch" in meal_type or "supper" in meal_type:
                categories["lunch_supper"].append(food)
            if "fruit" in meal_type:
                categories["fruits"].append(food)
            if "beverage" in meal_type:
                categories["beverages"].append(food)
            if "side" in meal_type:
                categories["side_dishes"].append(food)
        
        return categories
    
    @staticmethod
    def _select_food_with_priority(
        food_list: List[FoodRead], 
        body_goal: str, 
        prefer_high_calorie: bool = True
    ) -> FoodRead:
        """
        Select food based on body goal priorities.
        For muscle gain: prefer higher calorie foods
        For weight loss: prefer lower calorie foods
        For maintenance: balanced selection
        """
        if not food_list:
            return None
        
        if body_goal == BodyGoal.MUSCLE_GAIN.name and prefer_high_calorie:
            sorted_foods = sorted(food_list, key=lambda x: x.calories.total, reverse=True)
            top_30_percent = max(1, len(sorted_foods) // 3)
            return random.choice(sorted_foods[:top_30_percent])
        
        elif body_goal == BodyGoal.WEIGHT_LOSS.name and not prefer_high_calorie:
            sorted_foods = sorted(food_list, key=lambda x: x.calories.total)
            bottom_30_percent = max(1, len(sorted_foods) // 3)
            return random.choice(sorted_foods[:bottom_30_percent])
        
        else:  # Maintenance or balanced selection
            return random.choice(food_list)
    
    @staticmethod
    def reference_portion_of(food: FoodRead) -> float:
        """The weight the food's calorie figures are quoted against."""
        reference = getattr(food, 'reference_portion_grams', None) or 100
        return float(reference)

    @staticmethod
    def calories_per_gram(food: FoodRead) -> float:
        """Energy density. The single place the reference portion is divided out.

        `calories.total` is quoted per `reference_portion_grams`, not per 100 g.
        Callers used to treat it as a per-100 g figure, which mis-sized every
        portion of a food referenced at any other weight.
        """
        if not food.calories or not food.calories.total:
            return 0.0
        return food.calories.total / MealPlanHelpers.reference_portion_of(food)

    @staticmethod
    def calories_per_100g(food: FoodRead) -> float:
        """Energy density normalised to 100 g, for display."""
        return round(MealPlanHelpers.calories_per_gram(food) * 100, 2)

    @staticmethod
    def calories_for_grams(food: FoodRead, grams: float) -> float:
        """Energy in a given portion."""
        return round(MealPlanHelpers.calories_per_gram(food) * grams, 1)

    @staticmethod
    def _calculate_grams_for_calories(
        food: FoodRead,
        target_calories: float,
        min_grams: float,
        max_grams: float
    ) -> float:
        """Grams needed to hit a calorie target, clamped to the allowed band.

        Takes the food rather than a density figure so the reference portion is
        resolved in one place and cannot be assumed wrong by a caller.
        """
        per_gram = MealPlanHelpers.calories_per_gram(food)
        if per_gram <= 0:
            return min_grams

        ideal_grams = target_calories / per_gram
        optimal_grams = max(min_grams, min(ideal_grams, max_grams))

        return round(optimal_grams, 1)

    @staticmethod
    def _calculate_macros_for_portion(
        food: FoodRead,
        grams: float
    ) -> MacroBreakdown:
        """Macro breakdown for a portion, scaled from the reference portion.

        Every nutrient in BreakdownSchema is optional and defaults to None, so a
        food with an incomplete breakdown would otherwise raise AttributeError
        part-way through generating a week.
        """
        multiplier = grams / MealPlanHelpers.reference_portion_of(food)
        breakdown = food.calories.breakdown if food.calories else None

        def amount(nutrient: str) -> float:
            entry = getattr(breakdown, nutrient, None) if breakdown else None
            if entry is None or entry.amount is None:
                return 0.0
            return round(entry.amount * multiplier, 1)

        return MacroBreakdown(
            protein_g=amount("protein"),
            carbs_g=amount("carbohydrate"),
            fat_g=amount("fat"),
            fiber_g=amount("fiber"),
        )
    
    @staticmethod
    def _create_selected_food(food: FoodRead, grams: float) -> SelectedFood:
        """Build a SelectedFood with calories, servings and macros for a portion.

        The reference portion is read off the food itself rather than assumed,
        so `calories_per_100g` is now genuinely per 100 g and matches what
        _hydrate_meal_plan computes when the plan is read back.
        """
        servings = ServingSizeHelper.calculate_servings(
            grams,
            food.macro_nutrient,
            food.meal_type
        )

        return SelectedFood(
            id=str(food.food_id),
            name=food.name,
            image_url=food.image_url,
            grams=grams,
            servings=servings,
            calories_per_100g=MealPlanHelpers.calories_per_100g(food),
            total_calories=MealPlanHelpers.calories_for_grams(food, grams),
            macros=MealPlanHelpers._calculate_macros_for_portion(food, grams),
        )
    
    @staticmethod
    def _add_or_update_food(
        meal_items: List[SelectedFood], 
        new_food: SelectedFood
    ) -> Tuple[float, MacroBreakdown]:
        """
        Add a new food to meal or update grams if it already exists.
        Returns the calories added and macros added.
        """
        for existing_food in meal_items:
            if existing_food.id == new_food.id:
                # Food already exists, increase grams
                existing_food.grams += new_food.grams
                existing_food.servings += new_food.servings
                existing_food.total_calories += new_food.total_calories
                
                # Update macros
                existing_food.macros.protein_g += new_food.macros.protein_g
                existing_food.macros.carbs_g += new_food.macros.carbs_g
                existing_food.macros.fat_g += new_food.macros.fat_g
                existing_food.macros.fiber_g += new_food.macros.fiber_g
                
                return new_food.total_calories, new_food.macros
        
        # Food doesn't exist, add it
        meal_items.append(new_food)
        return new_food.total_calories, new_food.macros
    
    # -------------------------------------------------------------------------
    # GENERATION
    # -------------------------------------------------------------------------

    @staticmethod
    def _grams_for_protein(
        food: FoodRead,
        target_protein_g: float,
        min_grams: float,
        max_grams: float,
    ) -> float:
        """Grams needed to deliver a protein target, clamped to the band.

        Falls back to the minimum for a food with no protein data rather than
        dividing by zero.
        """
        protein_per_gram = MealPlanHelpers._macro_profile(food).protein_g / 100.0
        if protein_per_gram <= 0:
            return min_grams

        grams = target_protein_g / protein_per_gram
        return round(max(min_grams, min(grams, max_grams)), 1)

    @staticmethod
    def _macro_profile(food: FoodRead) -> MacroBreakdown:
        """A food's macros at a fixed portion, for ranking only.

        Cosine similarity is scale-invariant, so the portion here does not
        influence the outcome — 100 g simply keeps the numbers readable.
        """
        return MealPlanHelpers._calculate_macros_for_portion(food, 100)

    @staticmethod
    def _fill_slot(
        slot: Slot,
        candidates: List[FoodRead],
        calorie_budget: float,
        protein_budget: float,
        gap: MacroBreakdown,
        body_goal: str,
        grams_config: dict,
        densest: float,
        rng,
        variety: VarietyTracker,
        position: float,
        ledger: Optional[PantryLedger] = None,
        standings: Optional[Dict] = None,
    ) -> Optional[Placement]:
        """Score every candidate for one slot and take a weighted pick.

        With a ledger, only foods still in stock are considered, the portion is
        capped by what remains, and the take is recorded.
        """
        if ledger is not None:
            candidates = ledger.usable_foods(candidates)

        if not candidates:
            return None

        # Honour an explicit rejection, but only while something else can fill
        # the slot — an empty plate is a worse answer than a food they dislike.
        rejected = suppressed_foods(standings)
        if rejected:
            preferred = [f for f in candidates if str(f.food_id) not in rejected]
            candidates = preferred or candidates

        scored = []
        for food in candidates:
            fit = macro_fit(MealPlanHelpers._macro_profile(food), gap)
            tilt = goal_fit(MealPlanHelpers.calories_per_gram(food), body_goal, densest)
            repetition = variety.penalty(food.food_id, position)

            if ledger is not None:
                # Food near expiry should be eaten first, so a *low* waste value
                # must raise the score — hence the penalty is what is left.
                repetition += waste_penalty(ledger, food.food_id)

            liking = affinity((standings or {}).get(str(food.food_id), {}))
            scored.append((food, score_candidate(fit, tilt, repetition, liking)))

        chosen = softmax_choice(scored, rng)
        if chosen is None:
            return None

        band_min = grams_config[f"{slot.band}_min_grams"]
        band_max = grams_config[f"{slot.band}_max_grams"]

        if slot.size_by == "protein" and protein_budget > 0:
            grams = MealPlanHelpers._grams_for_protein(chosen, protein_budget, band_min, band_max)
        else:
            grams = MealPlanHelpers._calculate_grams_for_calories(
                chosen, calorie_budget * slot.share, band_min, band_max
            )

        if ledger is not None:
            # What the ledger quotes is worked out per food, and cannot know
            # what else is drawing on the same bag of flour. So the portion is
            # what it actually managed to serve, not what was asked for.
            grams = ledger.take(chosen.food_id, ledger.cap(chosen.food_id, grams))
            if grams < MIN_USABLE_GRAMS:
                # Too little to be a portion. Give back what it cost rather than
                # leaving stock spent on a plate that never happened.
                if grams > 0:
                    ledger.restore(chosen.food_id, grams)
                return None

        variety.record(chosen.food_id, position)
        return Placement(
            food=chosen,
            slot=slot,
            selected=MealPlanHelpers._create_selected_food(chosen, grams),
        )

    @staticmethod
    def _reconcile_day(
        placements: List[Placement],
        target_calories: float,
        tolerance: float = CALORIE_TOLERANCE,
        max_passes: int = 6,
        ledger: Optional[PantryLedger] = None,
    ) -> float:
        """Resize elastic portions until the day lands near its calorie target.

        Portions are first sized slot by slot against a share of the meal's
        budget, then clamped into the goal's gram band. The clamp is what makes
        a day miss: nothing redistributed the shortfall or the excess. This pass
        does, scaling the elastic items together and re-running because clamping
        one item hands its remainder to the others.

        With a ledger, a portion can only grow into stock that is still there,
        and shrinking one returns the difference for later days to use.
        """
        def total() -> float:
            return sum(p.selected.total_calories for p in placements)

        def ceiling_for(placement: Placement) -> float:
            if ledger is None:
                return ABSOLUTE_MAX_GRAMS
            # Its own portion plus whatever is left — cooked, or still in the
            # ingredients it could be made from.
            return min(
                ABSOLUTE_MAX_GRAMS,
                placement.selected.grams + ledger.supply(placement.food.food_id),
            )

        elastic = [p for p in placements if p.slot.elastic]

        for _ in range(max_passes):
            actual = total()

            if actual <= 0 or abs(actual - target_calories) <= tolerance * target_calories:
                return actual

            adjustable = sum(p.selected.total_calories for p in elastic)
            if adjustable <= 0:
                return actual

            desired = adjustable + (target_calories - actual)
            if desired <= 0:
                desired = ABSOLUTE_MIN_GRAMS

            scale = desired / adjustable
            moved = False

            for placement in elastic:
                previous = placement.selected.grams
                grams = previous * scale
                grams = round(max(ABSOLUTE_MIN_GRAMS, min(grams, ceiling_for(placement))), 1)

                if grams == previous:
                    continue

                if ledger is not None:
                    delta = grams - previous
                    if delta > 0:
                        # Growing may fall short of the ceiling for the same
                        # reason a first helping can: the estimate was per food.
                        grams = round(
                            previous + ledger.take(placement.food.food_id, delta), 1
                        )
                        if grams == previous:
                            continue
                    else:
                        ledger.restore(placement.food.food_id, -delta)

                placement.resize(grams)
                moved = True

            if not moved:
                break

        return total()

    @staticmethod
    def _build_week(
        food_list: List[FoodRead],
        daily_calorie_target: float,
        body_goal: str,
        weight_kg: Optional[float],
        seed_parts: Sequence,
        ledger: Optional[PantryLedger] = None,
        standings: Optional[Dict] = None,
        day_names: Optional[Sequence[str]] = None,
    ) -> Tuple[List[Dict], List[Shortfall]]:
        """The shared loop behind both modes.

        ``day_names`` plans only those days, in that order; a whole week if
        absent.

        Library mode passes no ledger and every slot draws from the whole
        library; pantry mode passes one and the candidate pool shrinks as stock
        is consumed. Everything else — templates, scoring, variety,
        reconciliation — is identical, which is the point.
        """
        # The invariant rather than a repeat of the caller's filtering. Every
        # route into generation passes through here — library, pantry, and
        # whatever is written next — so a pool assembled somewhere that forgot
        # still cannot put flour on a plate. The filtering upstream is what
        # keeps the counts and the viability verdict honest; this is what keeps
        # the plate right.
        unservable = [food for food in food_list if not food.is_plannable]
        if unservable:
            logger.warning(
                "Dropping %d base ingredients from the candidate pool: %s",
                len(unservable), ", ".join(food.name for food in unservable[:5]),
            )
            food_list = [food for food in food_list if food.is_plannable]

        if body_goal not in MealPlanHelpers.CALORIE_DISTRIBUTION:
            logger.warning("Unknown body goal %s, defaulting to MAINTENANCE", body_goal)
            body_goal = BodyGoal.MAINTENANCE.name

        distribution = MealPlanHelpers.CALORIE_DISTRIBUTION[body_goal]
        grams_config = MealPlanHelpers.GRAMS_RANGES[body_goal]
        targets = macro_targets(daily_calorie_target, body_goal, weight_kg)

        densest = max(
            (MealPlanHelpers.calories_per_gram(food) for food in food_list),
            default=0.0,
        )

        by_meal = {meal: group_by_role(food_list, meal) for meal in Meal}

        rng = seeded_rng(*seed_parts) if seed_parts else Random()
        variety = VarietyTracker()
        days = day_names or [
            "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"
        ]

        meal_plan: List[Dict] = []
        shortfalls: List[Shortfall] = []

        for day_index, day in enumerate(days):
            placements: Dict[Meal, List[Placement]] = {meal: [] for meal in Meal}
            consumed = MacroBreakdown(protein_g=0.0, carbs_g=0.0, fat_g=0.0, fiber_g=0.0)

            for meal_index, meal in enumerate(Meal):
                budget = daily_calorie_target * distribution[meal.value]
                protein_budget = targets.protein_g * distribution[meal.value]
                position = VarietyTracker.position(day_index, meal_index)

                for slot in MEAL_TEMPLATES[meal]:
                    placement = MealPlanHelpers._fill_slot(
                        slot,
                        by_meal[meal][slot.role],
                        budget,
                        protein_budget,
                        remaining_gap(targets, consumed),
                        body_goal,
                        grams_config,
                        densest,
                        rng,
                        variety,
                        position,
                        ledger,
                        standings,
                    )

                    if placement is None:
                        if slot.required:
                            shortfalls.append(Shortfall(
                                day=day,
                                meal=meal.value,
                                role=slot.role.value,
                                needed_grams=grams_config[f"{slot.band}_min_grams"],
                            ))
                        continue

                    placements[meal].append(placement)
                    macros = placement.selected.macros
                    consumed = MacroBreakdown(
                        protein_g=round(consumed.protein_g + macros.protein_g, 1),
                        carbs_g=round(consumed.carbs_g + macros.carbs_g, 1),
                        fat_g=round(consumed.fat_g + macros.fat_g, 1),
                        fiber_g=round(consumed.fiber_g + macros.fiber_g, 1),
                    )

            flat = [p for meal in Meal for p in placements[meal]]
            MealPlanHelpers._reconcile_day(flat, daily_calorie_target, ledger=ledger)

            day_calories = 0.0
            day_macros = MacroBreakdown(protein_g=0.0, carbs_g=0.0, fat_g=0.0, fiber_g=0.0)
            meals_response: Dict[str, List[SelectedFood]] = {meal.value: [] for meal in Meal}

            for meal in Meal:
                for placement in placements[meal]:
                    MealPlanHelpers._add_or_update_food(
                        meals_response[meal.value], placement.selected
                    )
                    day_calories += placement.selected.total_calories
                    macros = placement.selected.macros
                    day_macros = MacroBreakdown(
                        protein_g=round(day_macros.protein_g + macros.protein_g, 1),
                        carbs_g=round(day_macros.carbs_g + macros.carbs_g, 1),
                        fat_g=round(day_macros.fat_g + macros.fat_g, 1),
                        fiber_g=round(day_macros.fiber_g + macros.fiber_g, 1),
                    )

            meal_plan.append({
                "day": day,
                "meal_plan": meals_response,
                "total_calories": round(day_calories, 1),
                "total_macros": day_macros,
            })

        weekly_total = sum(day["total_calories"] for day in meal_plan)
        logger.info(
            "Generated plan — weekly %.0f kcal, average daily %.0f (target %.0f), %d unfilled slots",
            weekly_total, weekly_total / len(days), daily_calorie_target, len(shortfalls),
        )

        return meal_plan, shortfalls

    @staticmethod
    async def generate_user_meal_plan(
        db: Session,
        food_list: List[FoodRead],
        daily_calorie_target: float,
        body_goal: str,
        weight_kg: Optional[float] = None,
        seed_parts: Sequence = (),
        standings: Optional[Dict] = None,
        day_names: Optional[Sequence[str]] = None,
    ) -> List[Dict]:
        """Build a week from the whole food library."""
        days, _ = MealPlanHelpers._build_week(
            food_list, daily_calorie_target, body_goal, weight_kg, seed_parts,
            standings=standings, day_names=day_names,
        )
        return days

    @staticmethod
    def _shopping_list(
        shortfalls: List[Shortfall],
        library: List[FoodRead],
        ledger: PantryLedger,
        per_role: int = 3,
    ) -> List[Dict]:
        """Turn unfilled slots into something the user can buy.

        The list is the shortfall expressed as a purchase: what role ran out,
        how much of it the week still needs, and a few foods from the library
        that would fill it — excluding anything the user still has stock of,
        since telling someone to buy what is already in their kitchen is noise.
        A food they have run out of stays eligible: that is precisely what
        needs restocking.
        """
        needed: Dict[str, float] = {}
        occasions: Dict[str, int] = {}
        meals: Dict[str, set] = {}

        for shortfall in shortfalls:
            needed[shortfall.role] = needed.get(shortfall.role, 0.0) + shortfall.needed_grams
            occasions[shortfall.role] = occasions.get(shortfall.role, 0) + 1
            meals.setdefault(shortfall.role, set()).add(shortfall.meal)

        # Asked of the ledger rather than read off the shelf, because having a
        # thing and being able to make it are now the same answer to "do I need
        # to buy this". Telling someone to buy mandazi when they have the flour,
        # milk and sugar for it is the noise this exists to avoid.
        #
        # A usable amount, not merely a non-zero one: 20 g of chicken left is
        # effectively out, and is exactly what the user needs to restock.
        def still_have(food) -> bool:
            return ledger.can_supply(food.food_id, MIN_USABLE_GRAMS)

        entries = []
        for role, grams in sorted(needed.items(), key=lambda item: -item[1]):
            affected = [meal.value for meal in Meal if meal.value in meals[role]]

            # Prefer foods that suit the meals that actually fell short — a
            # breakfast gap wants breakfast foods, not another supper staple.
            # Servable foods only. This list answers "what would fill Tuesday's
            # supper", so naming an ingredient here would be answering a
            # different question — that one belongs to the ingredient shopping
            # list, which expands the dish once it has been chosen.
            suitable = [
                food for food in library
                if food.is_plannable
                and resolve_role(food).value == role
                and not still_have(food)
            ]
            preferred = [
                food for food in suitable
                if any(suits_meal(food, meal) for meal in Meal if meal.value in meals[role])
            ]

            entries.append({
                "role": role,
                "needed_grams": round(grams, 1),
                "meals_affected": occasions[role],
                "meals": affected,
                "suggestions": [f.name for f in (preferred or suitable)][:per_role],
            })

        return entries

    @staticmethod
    async def generate_from_pantry(
        library: List[FoodRead],
        ledger: PantryLedger,
        daily_calorie_target: float,
        body_goal: str,
        weight_kg: Optional[float] = None,
        seed_parts: Sequence = (),
        standings: Optional[Dict] = None,
        day_names: Optional[Sequence[str]] = None,
    ) -> "PantryPlanResult":
        """Build a week from what the user actually has at home.

        Runs the same pipeline as library mode with the candidate pool
        restricted to what stock can serve and a ledger decrementing behind it.
        A week that stock cannot cover comes back partially filled with a
        shopping list rather than padded out with food the user does not own.

        The pool is worked out here rather than handed in, because "what is in
        stock" is no longer a question a caller can answer. A kitchen with maize
        and beans in it can put githeri on the table without a gram of githeri
        anywhere, and only the ledger — which holds the recipes — knows that.
        Callers used to pass the foods whose ids matched a pantry row, which
        after ingredients shipped was an almost empty list.
        """
        candidates = ledger.usable_foods(library)

        days, shortfalls = MealPlanHelpers._build_week(
            candidates, daily_calorie_target, body_goal, weight_kg, seed_parts,
            ledger, standings, day_names,
        )

        return PantryPlanResult(
            days=days,
            shortfalls=shortfalls,
            shopping_list=MealPlanHelpers._shopping_list(shortfalls, library, ledger),
        )
