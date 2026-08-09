from random import Random

import pytest

from controllers.helpers.meal_plan_scoring import (
    PROTEIN_G_PER_KG,
    ScoreWeights,
    goal_fit,
    macro_fit,
    macro_targets,
    remaining_gap,
    score_candidate,
    seeded_rng,
    softmax_choice,
)
from schemas.meal_plan_schema import MacroBreakdown
from utils.enums import BodyGoal


def macros(protein=0.0, carbs=0.0, fat=0.0, fiber=0.0) -> MacroBreakdown:
    return MacroBreakdown(protein_g=protein, carbs_g=carbs, fat_g=fat, fiber_g=fiber)


# ── macro targets ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "goal", [BodyGoal.WEIGHT_LOSS.name, BodyGoal.MUSCLE_GAIN.name, BodyGoal.MAINTENANCE.name]
)
def test_targets_account_for_the_whole_calorie_budget(goal):
    targets = macro_targets(2000, goal)

    energy = targets.protein_g * 4 + targets.carbs_g * 4 + targets.fat_g * 9
    assert energy == pytest.approx(2000, rel=0.02)


def test_an_unknown_goal_falls_back_to_maintenance():
    assert macro_targets(2000, "NONSENSE") == macro_targets(2000, BodyGoal.MAINTENANCE.name)


def test_bodyweight_raises_the_protein_floor():
    """A percentage of intake is a poor proxy for a protein requirement, which
    scales with mass. A heavy user on a low intake needs the floor."""
    without = macro_targets(1600, BodyGoal.MUSCLE_GAIN.name)
    with_weight = macro_targets(1600, BodyGoal.MUSCLE_GAIN.name, weight_kg=95)

    expected_floor = 95 * PROTEIN_G_PER_KG[BodyGoal.MUSCLE_GAIN.name]
    assert with_weight.protein_g == pytest.approx(expected_floor, rel=0.01)
    assert with_weight.protein_g > without.protein_g


def test_the_floor_never_lowers_the_target():
    heavy_intake = macro_targets(4000, BodyGoal.MUSCLE_GAIN.name, weight_kg=50)
    assert heavy_intake.protein_g == macro_targets(4000, BodyGoal.MUSCLE_GAIN.name).protein_g


def test_missing_metrics_still_produce_targets():
    """No weight must degrade to the split, not to an error."""
    assert macro_targets(2000, BodyGoal.MAINTENANCE.name, weight_kg=None).protein_g > 0


# ── remaining gap ─────────────────────────────────────────────────────────────

def test_gap_is_what_is_left():
    gap = remaining_gap(macros(150, 200, 60, 30), macros(50, 80, 20, 10))
    assert (gap.protein_g, gap.carbs_g, gap.fat_g, gap.fiber_g) == (100.0, 120.0, 40.0, 20.0)


def test_an_overshoot_clamps_to_zero_rather_than_going_negative():
    """A negative gap would invert the cosine and start pulling toward foods the
    day has already had too much of."""
    gap = remaining_gap(macros(100, 100, 100, 100), macros(200, 200, 200, 200))
    assert (gap.protein_g, gap.carbs_g, gap.fat_g) == (0.0, 0.0, 0.0)


# ── macro fit: the term that replaces random.choice ───────────────────────────

def test_a_food_matching_the_gap_exactly_scores_one():
    assert macro_fit(macros(30, 40, 10), macros(30, 40, 10)) == pytest.approx(1.0)


def test_fit_is_scale_invariant():
    """Ranking must not depend on the portion size chosen later."""
    gap = macros(30, 40, 10)
    assert macro_fit(macros(3, 4, 1), gap) == pytest.approx(macro_fit(macros(300, 400, 100), gap))


def test_orthogonal_profiles_score_zero():
    assert macro_fit(macros(protein=50), macros(carbs=50)) == pytest.approx(0.0)


def test_protein_beats_starch_when_protein_is_short():
    gap = macros(protein=80, carbs=5, fat=5)

    assert macro_fit(macros(protein=25, carbs=1), gap) > macro_fit(macros(carbs=45, protein=2), gap)


def test_starch_beats_protein_once_protein_is_met():
    """The whole point of scoring against the *remaining* gap."""
    gap = macros(protein=0, carbs=120, fat=10)

    assert macro_fit(macros(carbs=45, protein=2), gap) > macro_fit(macros(protein=25, carbs=1), gap)


@pytest.mark.parametrize(
    "description,food,gap",
    [
        ("food has no macro data", macros(), macros(30, 40, 10)),
        ("day is fully met", macros(30, 40, 10), macros()),
        ("both empty", macros(), macros()),
    ],
)
def test_degenerate_vectors_score_zero_rather_than_dividing_by_zero(description, food, gap):
    assert macro_fit(food, gap) == 0.0, description


def test_fibre_does_not_steer_the_choice():
    """Fibre is a floor, not a budget; including it would drag every slot
    toward vegetables."""
    gap = macros(protein=50, carbs=50, fat=20)
    assert macro_fit(macros(30, 30, 12, fiber=0), gap) == pytest.approx(
        macro_fit(macros(30, 30, 12, fiber=999), gap)
    )


# ── goal fit ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "goal,dense_expected_higher",
    [(BodyGoal.MUSCLE_GAIN.name, True), (BodyGoal.WEIGHT_LOSS.name, False)],
)
def test_density_tilt_follows_the_goal(goal, dense_expected_higher):
    dense = goal_fit(5.0, goal, densest=5.0)
    light = goal_fit(0.5, goal, densest=5.0)

    assert (dense > light) is dense_expected_higher


def test_maintenance_is_neutral_on_density():
    assert goal_fit(5.0, BodyGoal.MAINTENANCE.name, densest=5.0) == 0.0


def test_no_densest_reference_is_safe():
    assert goal_fit(3.0, BodyGoal.MUSCLE_GAIN.name, densest=0) == 0.0


# ── combining ─────────────────────────────────────────────────────────────────

def test_macro_fit_dominates_the_density_tilt():
    weights = ScoreWeights()
    good_fit_light = score_candidate(macro_fit_value=0.9, goal_fit_value=0.0, weights=weights)
    poor_fit_dense = score_candidate(macro_fit_value=0.2, goal_fit_value=1.0, weights=weights)

    assert good_fit_light > poor_fit_dense


def test_a_penalty_lowers_the_score():
    assert score_candidate(0.8, 0.5, penalty_value=1.0) < score_candidate(0.8, 0.5)


# ── selection ─────────────────────────────────────────────────────────────────

def test_zero_temperature_takes_the_best():
    scored = [("low", 0.1), ("best", 0.9), ("mid", 0.5)]
    assert softmax_choice(scored, Random(1), temperature=0) == "best"


def test_selection_never_leaves_the_top_k():
    scored = [(f"item{i}", i / 10) for i in range(20)]
    picks = {softmax_choice(scored, Random(seed), top_k=3) for seed in range(200)}

    assert picks <= {"item19", "item18", "item17"}


def test_selection_favours_the_higher_score():
    scored = [("best", 1.0), ("worst", 0.0)]
    picks = [softmax_choice(scored, Random(seed), top_k=2) for seed in range(200)]

    assert picks.count("best") > picks.count("worst")


def test_an_empty_candidate_list_returns_none():
    assert softmax_choice([], Random(1)) is None


def test_a_single_candidate_is_always_chosen():
    assert softmax_choice([("only", 0.0)], Random(1)) == "only"


def test_identical_scores_do_not_crash():
    scored = [("a", 0.5), ("b", 0.5), ("c", 0.5)]
    assert softmax_choice(scored, Random(1)) in {"a", "b", "c"}


def test_large_scores_do_not_overflow():
    """Exponentiating raw scores would blow up; they are shifted by the max."""
    scored = [("a", 1000.0), ("b", 999.0)]
    assert softmax_choice(scored, Random(1)) in {"a", "b"}


# ── reproducibility ───────────────────────────────────────────────────────────

def test_the_same_seed_gives_the_same_sequence():
    a = [seeded_rng("user-1", 2026, 32).random() for _ in range(5)]
    b = [seeded_rng("user-1", 2026, 32).random() for _ in range(5)]
    assert a == b


@pytest.mark.parametrize(
    "other", [("user-2", 2026, 32), ("user-1", 2026, 33), ("user-1", 2027, 32)]
)
def test_changing_any_seed_part_changes_the_sequence(other):
    base = seeded_rng("user-1", 2026, 32).random()
    assert seeded_rng(*other).random() != base
