from collections import Counter

import pytest

from controllers.helpers.food_roles import FoodRole, Meal, resolve_role
from controllers.helpers.meal_plan_helpers import (
    ABSOLUTE_MAX_GRAMS,
    ABSOLUTE_MIN_GRAMS,
    CALORIE_TOLERANCE,
    MealPlanHelpers,
    Placement,
    Slot,
)
from controllers.helpers.meal_plan_scoring import VarietyTracker
from tests.test_meal_plan_generation import food, generate, library
from utils.enums import BodyGoal


# ── VarietyTracker ────────────────────────────────────────────────────────────

def test_an_unused_food_carries_no_penalty():
    assert VarietyTracker().penalty("beef", position=3.0) == 0.0


def test_using_a_food_creates_a_penalty():
    tracker = VarietyTracker()
    tracker.record("beef", 0.0)

    assert tracker.penalty("beef", 0.0) > 0


def test_the_penalty_decays_with_distance():
    tracker = VarietyTracker(half_life=2.0)
    tracker.record("beef", 0.0)

    same_meal = tracker.penalty("beef", 0.0)
    next_day = tracker.penalty("beef", 1.0)
    much_later = tracker.penalty("beef", 6.0)

    assert same_meal > next_day > much_later


def test_a_repeat_within_a_day_is_penalised_harder_than_one_days_later():
    """Sukuma at lunch and supper is a worse look than Sukuma on Monday and
    Thursday, and one decay curve should express that."""
    tracker = VarietyTracker(half_life=2.0)
    tracker.record("sukuma", VarietyTracker.position(day_index=0, meal_index=1))

    same_day_supper = tracker.penalty("sukuma", VarietyTracker.position(0, 2))
    three_days_on = tracker.penalty("sukuma", VarietyTracker.position(3, 1))

    assert same_day_supper > three_days_on


def test_repeated_uses_accumulate():
    """A food eaten three days running should be pushed down harder than one
    eaten once."""
    once, thrice = VarietyTracker(), VarietyTracker()

    once.record("rice", 0.0)
    for day in range(3):
        thrice.record("rice", float(day))

    assert thrice.penalty("rice", 3.0) > once.penalty("rice", 3.0)


def test_foods_are_tracked_independently():
    tracker = VarietyTracker()
    tracker.record("rice", 0.0)

    assert tracker.penalty("ugali", 0.0) == 0.0


@pytest.mark.parametrize("half_life", [0, -1])
def test_a_nonsense_half_life_is_rejected(half_life):
    with pytest.raises(ValueError):
        VarietyTracker(half_life=half_life)


def test_position_orders_meals_within_a_day():
    positions = [VarietyTracker.position(0, i) for i in range(3)]

    assert positions == sorted(positions)
    assert positions[-1] < VarietyTracker.position(1, 0)


# ── reconciliation ────────────────────────────────────────────────────────────

def placement(name, role_food, grams, *, elastic=True, band="main") -> Placement:
    slot = Slot(resolve_role(role_food), share=0.5, band=band, elastic=elastic)
    return Placement(
        food=role_food,
        slot=slot,
        selected=MealPlanHelpers._create_selected_food(role_food, grams),
    )


def staple(name="Rice"):
    return food(name, "lunch or supper", "carbohydrate", 3, 28, 0.4)


def protein_food(name="Chicken"):
    return food(name, "lunch or supper", "protein", 27, 0, 7)


def total(placements):
    return sum(p.selected.total_calories for p in placements)


def test_a_day_under_target_is_scaled_up():
    placements = [placement("Rice", staple(), 100)]
    start = total(placements)

    MealPlanHelpers._reconcile_day(placements, target_calories=start * 2)

    assert total(placements) == pytest.approx(start * 2, rel=CALORIE_TOLERANCE)


def test_a_day_over_target_is_scaled_down():
    placements = [placement("Rice", staple(), 400)]
    start = total(placements)

    MealPlanHelpers._reconcile_day(placements, target_calories=start / 2)

    assert total(placements) == pytest.approx(start / 2, rel=CALORIE_TOLERANCE)


def test_a_day_already_on_target_is_left_alone():
    placements = [placement("Rice", staple(), 200)]
    before = placements[0].selected.grams

    MealPlanHelpers._reconcile_day(placements, target_calories=total(placements))

    assert placements[0].selected.grams == before


def test_protein_portions_are_not_resized():
    """Protein is the target the macro split works hardest to hit; shrinking it
    to fix a calorie overshoot would undo the thing that makes a plan correct."""
    chicken = placement("Chicken", protein_food(), 200, elastic=False)
    rice = placement("Rice", staple(), 200)
    protein_grams_before = chicken.selected.grams

    MealPlanHelpers._reconcile_day([chicken, rice], target_calories=total([chicken, rice]) / 2)

    assert chicken.selected.grams == protein_grams_before
    assert rice.selected.grams < 200


def test_reconciliation_respects_the_absolute_floor():
    placements = [placement("Rice", staple(), 200)]

    MealPlanHelpers._reconcile_day(placements, target_calories=1)

    assert placements[0].selected.grams >= ABSOLUTE_MIN_GRAMS


def test_reconciliation_respects_the_absolute_ceiling():
    placements = [placement("Rice", staple(), 200)]

    MealPlanHelpers._reconcile_day(placements, target_calories=100_000)

    assert placements[0].selected.grams <= ABSOLUTE_MAX_GRAMS


def test_reconciliation_may_leave_the_preferred_band():
    """The bands are a preference. A target only reachable outside them should
    be reached, or the clamp simply reinstates the drift it was added to fix."""
    placements = [placement("Rice", staple(), 200)]

    MealPlanHelpers._reconcile_day(placements, target_calories=total(placements) * 0.2)

    assert placements[0].selected.grams < 100  # below every goal's main_min band


def test_a_day_with_no_elastic_items_is_returned_unchanged():
    chicken = placement("Chicken", protein_food(), 200, elastic=False)
    before = chicken.selected.grams

    MealPlanHelpers._reconcile_day([chicken], target_calories=50)

    assert chicken.selected.grams == before


def test_an_empty_day_does_not_raise():
    assert MealPlanHelpers._reconcile_day([], target_calories=2000) == 0


def test_the_scaling_is_shared_across_elastic_items():
    rice = placement("Rice", staple("Rice"), 200)
    ugali = placement("Ugali", staple("Ugali"), 200)

    MealPlanHelpers._reconcile_day([rice, ugali], target_calories=total([rice, ugali]) / 2)

    assert rice.selected.grams < 200
    assert ugali.selected.grams < 200


def test_macros_are_recomputed_when_a_portion_changes():
    placements = [placement("Rice", staple(), 100)]
    before = placements[0].selected.macros.carbs_g

    MealPlanHelpers._reconcile_day(placements, target_calories=total(placements) * 2)

    assert placements[0].selected.macros.carbs_g > before


# ── end to end ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("goal", [g.name for g in BodyGoal])
@pytest.mark.parametrize("target", [1600, 2000, 2400, 3000])
def test_every_generated_day_lands_near_its_target(goal, target):
    """The measurable promise of the whole batch: before reconciliation this
    drifted by as much as 52%."""
    for day in generate(library(), target, goal, ("d", 2026, 32)):
        drift = abs(day["total_calories"] - target) / target
        assert drift <= 0.15, f"{goal} {target}: {day['day']} was {day['total_calories']:.0f}"


def test_a_rich_library_gets_used_broadly():
    foods = library()
    plan = generate(foods, 2400, BodyGoal.MAINTENANCE.name, ("d", 2026, 32))
    used = {item.name for day in plan for meal in Meal for item in day["meal_plan"][meal.value]}

    assert len(used) >= len(foods) * 0.75


def test_no_food_dominates_when_alternatives_exist():
    foods = library()
    plan = generate(foods, 2400, BodyGoal.MAINTENANCE.name, ("d", 2026, 32))
    counts = Counter(
        item.name for day in plan for meal in Meal for item in day["meal_plan"][meal.value]
    )

    alternatives = Counter(resolve_role(f) for f in foods)
    for food_item in foods:
        if alternatives[resolve_role(food_item)] > 1:
            assert counts[food_item.name] <= 10, f"{food_item.name} used {counts[food_item.name]}x"


def test_a_role_with_one_candidate_still_fills_every_day():
    """The penalty is relative within a slot's candidates, so a sole option is
    still chosen rather than the slot being left empty."""
    foods = [f for f in library() if resolve_role(f) is not FoodRole.VEGETABLE]
    foods.append(food("Sukuma Wiki", "lunch or supper", "fiber", 3, 6, 0.5, fiber=4))

    plan = generate(foods, 2400, BodyGoal.MAINTENANCE.name, ("d", 2026, 32))

    for day in plan:
        names = [i.name for i in day["meal_plan"][Meal.LUNCH.value]]
        assert "Sukuma Wiki" in names


def test_variety_reduces_same_day_repeats():
    foods = library()
    plan = generate(foods, 2400, BodyGoal.MAINTENANCE.name, ("d", 2026, 32))

    repeats = 0
    for day in plan:
        names = [i.name for meal in Meal for i in day["meal_plan"][meal.value]]
        repeats += len(names) - len(set(names))

    assert repeats <= 7, f"{repeats} same-day repeats across the week"
