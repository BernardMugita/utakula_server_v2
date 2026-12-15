import asyncio
import uuid

import pytest

from controllers.helpers.food_roles import FoodRole, Meal, resolve_role
from controllers.helpers.meal_plan_helpers import MEAL_TEMPLATES, MealPlanHelpers
from schemas.calorie_schema import BreakdownSchema, CalorieRead, FoodRead, NutrientBreakdown
from utils.enums import BodyGoal


def nutrient(amount, kcal_per_g):
    return NutrientBreakdown(amount=amount, calories=amount * kcal_per_g, unit="g")


def food(name, meal_type, macro_nutrient, protein, carbs, fat, fiber=1.0) -> FoodRead:
    """A food whose calorie total is consistent with its macros, per 100 g."""
    total = protein * 4 + carbs * 4 + fat * 9
    return FoodRead(
        food_id=uuid.uuid4(),
        image_url="x",
        name=name,
        macro_nutrient=macro_nutrient,
        meal_type=meal_type,
        reference_portion_grams=100,
        calories=CalorieRead(
            calorie_id=str(uuid.uuid4()),
            food_id=str(uuid.uuid4()),
            total=int(total) or 1,
            breakdown=BreakdownSchema(
                protein=nutrient(protein, 4),
                carbohydrate=nutrient(carbs, 4),
                fat=nutrient(fat, 9),
                fiber=nutrient(fiber, 2),
            ),
        ),
    )


def library():
    return [
        # main-meal staples
        food("Ugali", "lunch or supper", "carbohydrate", 2, 25, 0.5),
        food("Rice", "lunch or supper", "carbohydrate", 3, 28, 0.4),
        food("Chapati", "lunch or supper", "carbohydrate", 6, 40, 9),
        # main-meal proteins
        food("Beef Stew", "lunch or supper", "protein", 26, 3, 12),
        food("Tilapia", "lunch or supper", "protein", 22, 0, 5),
        food("Chicken", "lunch or supper", "protein", 27, 0, 7),
        # vegetables
        food("Sukuma Wiki", "lunch or supper", "fiber", 3, 6, 0.5, fiber=4),
        food("Cabbage", "lunch or supper", "fiber", 1, 5, 0.2, fiber=3),
        # breakfast
        food("Bread", "breakfast or snack", "carbohydrate", 8, 45, 3),
        food("Porridge", "breakfast or snack", "carbohydrate", 4, 20, 1),
        food("Eggs", "breakfast or snack", "protein", 13, 1, 11),
        # accompaniments
        food("Banana", "fruit", "carbohydrate", 1, 23, 0.3, fiber=3),
        food("Mango", "fruit", "carbohydrate", 1, 15, 0.2, fiber=2),
        food("Tea", "beverage", "carbohydrate", 0, 2, 0),
        food("Milk", "beverage", "protein", 3, 5, 3),
        food("Avocado", "side dish", "fat", 2, 9, 15, fiber=7),
    ]


def generate(foods=None, calories=2200, goal=BodyGoal.MAINTENANCE.name, seed=("u1", 2026, 32), **kw):
    return asyncio.run(
        MealPlanHelpers.generate_user_meal_plan(
            None, library() if foods is None else foods, calories, goal, seed_parts=seed, **kw
        )
    )


def roles_in(day, meal: Meal, foods):
    by_name = {f.name: resolve_role(f) for f in foods}
    return [by_name[item.name] for item in day["meal_plan"][meal.value]]


# ── shape ─────────────────────────────────────────────────────────────────────

def test_a_plan_covers_the_whole_week():
    plan = generate()

    assert len(plan) == 7
    assert [day["day"] for day in plan][0] == "Sunday"


def test_every_day_has_all_three_meals_populated():
    for day in generate():
        for meal in Meal:
            assert day["meal_plan"][meal.value], f"{day['day']} {meal.value} is empty"


# ── the original complaint ────────────────────────────────────────────────────

def test_main_meals_always_contain_a_protein():
    """The old generator drew one or two items from a single flat bucket, so a
    plate could come back as two starches and no protein."""
    foods = library()

    for day in generate(foods):
        for meal in (Meal.LUNCH, Meal.SUPPER):
            assert FoodRole.PROTEIN in roles_in(day, meal, foods), (
                f"{day['day']} {meal.value} has no protein"
            )


def test_main_meals_are_not_two_staples():
    foods = library()

    for day in generate(foods):
        for meal in (Meal.LUNCH, Meal.SUPPER):
            staples = roles_in(day, meal, foods).count(FoodRole.STAPLE)
            assert staples <= 1, f"{day['day']} {meal.value} has {staples} staples"


def test_a_slot_is_never_filled_twice():
    foods = library()

    for day in generate(foods):
        for meal in Meal:
            roles = roles_in(day, meal, foods)
            assert len(roles) == len(set(roles)), f"{day['day']} {meal.value} repeats a role"


def test_no_meal_exceeds_its_template():
    foods = library()

    for day in generate(foods):
        for meal in Meal:
            assert len(day["meal_plan"][meal.value]) <= len(MEAL_TEMPLATES[meal])


# ── macro targeting actually steers the result ────────────────────────────────

def test_muscle_gain_yields_more_protein_than_weight_loss():
    """Same calories, different goal — the macro split must change the plate,
    which it could not when selection was random.choice."""
    gain = generate(goal=BodyGoal.MUSCLE_GAIN.name, calories=2400)
    loss = generate(goal=BodyGoal.WEIGHT_LOSS.name, calories=2400)

    gain_protein = sum(day["total_macros"].protein_g for day in gain)
    loss_protein = sum(day["total_macros"].protein_g for day in loss)

    assert gain_protein > loss_protein


def test_bodyweight_raises_the_protein_delivered():
    light = generate(goal=BodyGoal.MUSCLE_GAIN.name, weight_kg=55)
    heavy = generate(goal=BodyGoal.MUSCLE_GAIN.name, weight_kg=100)

    assert sum(d["total_macros"].protein_g for d in heavy) >= sum(
        d["total_macros"].protein_g for d in light
    )


def test_days_carry_calories_and_macros():
    for day in generate():
        assert day["total_calories"] > 0
        assert day["total_macros"].protein_g > 0


# ── reproducibility ───────────────────────────────────────────────────────────

def names(plan):
    return [
        [item.name for meal in Meal for item in day["meal_plan"][meal.value]]
        for day in plan
    ]


def test_the_same_seed_reproduces_the_plan():
    assert names(generate(seed=("u1", 2026, 32))) == names(generate(seed=("u1", 2026, 32)))


def test_a_different_user_gets_a_different_plan():
    assert names(generate(seed=("u1", 2026, 32))) != names(generate(seed=("u2", 2026, 32)))


def test_a_new_week_gets_a_different_plan():
    assert names(generate(seed=("u1", 2026, 32))) != names(generate(seed=("u1", 2026, 33)))


def test_an_unseeded_call_still_works():
    """Falls back to an unseeded generator rather than failing."""
    plan = asyncio.run(
        MealPlanHelpers.generate_user_meal_plan(None, library(), 2000, BodyGoal.MAINTENANCE.name)
    )
    assert len(plan) == 7


# ── degradation when the library is thin ──────────────────────────────────────

def test_a_library_with_no_vegetables_still_produces_a_plan():
    foods = [f for f in library() if resolve_role(f) is not FoodRole.VEGETABLE]

    plan = generate(foods)

    assert len(plan) == 7
    for day in plan:
        assert FoodRole.VEGETABLE not in roles_in(day, Meal.LUNCH, foods)


def test_a_library_with_no_proteins_does_not_crash():
    """A required slot that cannot be filled is logged and skipped, not fatal."""
    foods = [f for f in library() if resolve_role(f) is not FoodRole.PROTEIN]

    plan = generate(foods)

    assert len(plan) == 7
    for day in plan:
        assert day["meal_plan"][Meal.LUNCH.value]


def test_an_empty_library_returns_empty_days_rather_than_raising():
    plan = generate([])

    assert len(plan) == 7
    assert all(day["total_calories"] == 0 for day in plan)


@pytest.mark.parametrize("goal", ["NONSENSE", "", None])
def test_an_unknown_goal_falls_back_to_maintenance(goal):
    assert len(generate(goal=goal)) == 7
