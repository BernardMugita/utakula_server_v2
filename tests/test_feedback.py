import uuid
from collections import Counter

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from controllers.helpers.feedback_helpers import (
    diff_signals,
    food_ids_in_plan,
    record_signals,
    standings_for,
)
from controllers.helpers.food_roles import Meal
from controllers.helpers.meal_plan_scoring import (
    AFFINITY_SATURATION,
    suppressed_foods,
    ScoreWeights,
    affinity,
    score_candidate,
)
from models.food_feedback_model import FeedbackSignal, FoodFeedbackModel
from models.models import Base
from models.user_model import UserModel
from tests.test_meal_plan_generation import generate, library
from utils.enums import BodyGoal


# ── affinity ──────────────────────────────────────────────────────────────────

def test_no_evidence_is_neutral():
    """An unrated food must score zero, so the model works on day one."""
    assert affinity({}) == 0.0


@pytest.mark.parametrize(
    "counts,expected_sign",
    [
        ({FeedbackSignal.KEPT: 3}, 1),
        ({FeedbackSignal.REMOVED: 2}, -1),
        ({FeedbackSignal.SWAPPED: 2}, -1),
        ({FeedbackSignal.DISLIKED: 1}, -1),
        ({FeedbackSignal.KEPT: 1, FeedbackSignal.REMOVED: 1}, -1),
    ],
)
def test_signals_push_in_the_right_direction(counts, expected_sign):
    value = affinity(counts)
    assert (value > 0) if expected_sign > 0 else (value < 0)


def test_removal_outweighs_being_kept():
    """A food survives an edit mostly by not being noticed; taking it out is a
    deliberate act and should count for more."""
    assert abs(affinity({FeedbackSignal.REMOVED: 1})) > affinity({FeedbackSignal.KEPT: 1})


def test_an_explicit_dislike_is_the_strongest_signal():
    assert affinity({FeedbackSignal.DISLIKED: 1}) < affinity({FeedbackSignal.REMOVED: 1})


def test_repeated_feedback_accumulates_but_saturates():
    once = affinity({FeedbackSignal.REMOVED: 1})
    twice = affinity({FeedbackSignal.REMOVED: 2})
    many = affinity({FeedbackSignal.REMOVED: 50})

    assert twice < once
    assert many < twice
    assert many > -1.0001, "must stay bounded"


@pytest.mark.parametrize("count", [1, 5, 20, 100])
def test_affinity_stays_within_bounds(count):
    for signal in (FeedbackSignal.KEPT, FeedbackSignal.DISLIKED):
        assert -1.0 <= affinity({signal: count}) <= 1.0


def test_unknown_signals_are_ignored_rather_than_crashing():
    assert affinity({"shrugged": 5}) == 0.0


def test_saturation_constant_is_reachable():
    """Sanity: a couple of removals should already be felt."""
    assert abs(affinity({FeedbackSignal.REMOVED: 2})) > 0.5


# ── how affinity interacts with the other terms ───────────────────────────────

def test_a_disliked_food_loses_to_a_comparable_alternative():
    liked = score_candidate(0.80, 0.0, affinity_value=0.0)
    disliked = score_candidate(0.80, 0.0, affinity_value=-1.0)

    assert disliked < liked


def test_affinity_does_not_override_a_clearly_better_macro_fit():
    """Preference should nudge, not dictate — otherwise a few edits could
    starve a user of the food their targets actually need. The weight is held
    below macro_fit's range so the best fit still wins on a wide gap."""
    great_fit_disliked = score_candidate(0.95, 0.0, affinity_value=-1.0)
    poor_fit_liked = score_candidate(0.20, 0.0, affinity_value=1.0)

    assert great_fit_disliked > poor_fit_liked


def test_the_weight_is_configurable():
    off = ScoreWeights(affinity=0.0)
    assert score_candidate(0.5, 0.0, affinity_value=-1.0, weights=off) == score_candidate(
        0.5, 0.0, affinity_value=0.0, weights=off
    )


# ── reading a plan payload ────────────────────────────────────────────────────

def test_food_ids_are_collected_across_every_meal():
    plan = [{
        "day": "Sunday",
        "meal_plan": {
            "breakfast": [{"id": "a"}],
            "lunch": [{"id": "b"}, {"id": "c"}],
            "supper": [],
        },
    }]

    assert food_ids_in_plan(plan) == {"a", "b", "c"}


@pytest.mark.parametrize(
    "plan",
    [
        None,
        [],
        [{"day": "Sunday"}],
        [{"day": "Sunday", "meal_plan": {}}],
        [{"day": "Sunday", "meal_plan": {"lunch": None}}],
        [{"day": "Sunday", "meal_plan": {"lunch": [{}]}}],
    ],
)
def test_malformed_payloads_yield_nothing_rather_than_raising(plan):
    assert food_ids_in_plan(plan) == set()


# ── inferring signals from an edit ────────────────────────────────────────────

def test_a_dropped_food_is_a_rejection_and_a_survivor_is_an_endorsement():
    signals = dict(diff_signals(before={"a", "b"}, after={"b"}))

    assert signals["a"] == FeedbackSignal.REMOVED
    assert signals["b"] == FeedbackSignal.KEPT


def test_foods_the_user_added_are_not_feedback_about_our_ranking():
    """They chose those themselves; they say nothing about what we suggested."""
    signals = dict(diff_signals(before={"a"}, after={"a", "new"}))

    assert "new" not in signals


def test_an_unchanged_plan_yields_only_endorsements():
    signals = diff_signals(before={"a", "b"}, after={"a", "b"})

    assert {s for _, s in signals} == {FeedbackSignal.KEPT}


def test_clearing_a_plan_rejects_everything():
    signals = diff_signals(before={"a", "b"}, after=set())

    assert {s for _, s in signals} == {FeedbackSignal.REMOVED}


# ── persistence ───────────────────────────────────────────────────────────────

@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(
        bind=engine,
        tables=[UserModel.__table__, FoodFeedbackModel.__table__],
    )
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def test_standings_group_by_food_and_signal(db):
    record_signals(db, "user-1", [
        ("rice", FeedbackSignal.REMOVED),
        ("rice", FeedbackSignal.REMOVED),
        ("rice", FeedbackSignal.KEPT),
        ("beef", FeedbackSignal.KEPT),
    ])
    db.commit()

    standings = standings_for(db, "user-1")

    assert standings["rice"] == {FeedbackSignal.REMOVED: 2, FeedbackSignal.KEPT: 1}
    assert standings["beef"] == {FeedbackSignal.KEPT: 1}


def test_standings_are_per_user(db):
    record_signals(db, "user-1", [("rice", FeedbackSignal.DISLIKED)])
    record_signals(db, "user-2", [("rice", FeedbackSignal.KEPT)])
    db.commit()

    assert standings_for(db, "user-1")["rice"] == {FeedbackSignal.DISLIKED: 1}
    assert standings_for(db, "user-2")["rice"] == {FeedbackSignal.KEPT: 1}


def test_a_user_with_no_history_has_no_standings(db):
    assert standings_for(db, "nobody") == {}


def test_recording_nothing_is_a_no_op(db):
    assert record_signals(db, "user-1", []) == 0


def test_feedback_is_append_only(db):
    """Events are kept rather than a running total, so the weighting can be
    retuned later without the evidence having been thrown away."""
    record_signals(db, "user-1", [("rice", FeedbackSignal.REMOVED)])
    record_signals(db, "user-1", [("rice", FeedbackSignal.REMOVED)])
    db.commit()

    assert db.query(FoodFeedbackModel).count() == 2


# ── end to end ────────────────────────────────────────────────────────────────

def test_an_explicitly_disliked_food_is_not_suggested_at_all():
    """An explicit rejection is a different statement from a preference: no
    soft weighting reliably means "stop offering me this"."""
    foods = library()
    target = next(f for f in foods if f.name == "Chicken")

    before = Counter(
        item.name
        for day in generate(foods, seed=("u", 2026, 32))
        for meal in Meal
        for item in day["meal_plan"][meal.value]
    )
    assert before["Chicken"] > 0, "fixture should suggest it without feedback"

    standings = {str(target.food_id): {FeedbackSignal.DISLIKED: 4}}
    after = Counter(
        item.name
        for day in generate(foods, seed=("u", 2026, 32), standings=standings)
        for meal in Meal
        for item in day["meal_plan"][meal.value]
    )

    assert after["Chicken"] == 0


def test_inferred_rejection_only_nudges_it_down():
    """Removing a food from a plan is preference, not a ban — it should be
    offered less, not never."""
    foods = library()
    target = next(f for f in foods if f.name == "Chicken")
    standings = {str(target.food_id): {FeedbackSignal.REMOVED: 5}}

    picks = Counter(
        item.name
        for day in generate(foods, seed=("u", 2026, 32), standings=standings)
        for meal in Meal
        for item in day["meal_plan"][meal.value]
    )

    assert picks["Beef Stew"] + picks["Tilapia"] > 0, "alternatives still used"


def test_a_dislike_is_overridden_when_nothing_else_can_fill_the_slot():
    """An empty plate is a worse answer than a food they would rather avoid."""
    foods = [f for f in library() if f.name != "Beef Stew" and f.name != "Tilapia"]
    target = next(f for f in foods if f.name == "Chicken")
    standings = {str(target.food_id): {FeedbackSignal.DISLIKED: 9}}

    plan = generate(foods, seed=("u", 2026, 32), standings=standings)

    for day in plan:
        assert day["meal_plan"][Meal.LUNCH.value], "lunch must still be built"


def test_feedback_on_one_food_leaves_the_plan_otherwise_intact():
    foods = library()
    target = next(f for f in foods if f.name == "Chicken")
    standings = {str(target.food_id): {FeedbackSignal.DISLIKED: 4}}

    plan = generate(foods, seed=("u", 2026, 32), standings=standings)

    assert len(plan) == 7
    for day in plan:
        for meal in (Meal.LUNCH, Meal.SUPPER):
            assert day["meal_plan"][meal.value], "meals must still be built"


@pytest.mark.parametrize(
    "counts,suppressed",
    [
        ({FeedbackSignal.DISLIKED: 1}, True),
        ({FeedbackSignal.DISLIKED: 9}, True),
        ({FeedbackSignal.REMOVED: 9}, False),
        ({FeedbackSignal.SWAPPED: 9}, False),
        ({FeedbackSignal.KEPT: 9}, False),
        ({}, False),
    ],
)
def test_only_an_explicit_dislike_suppresses(counts, suppressed):
    assert ("food-1" in suppressed_foods({"food-1": counts})) is suppressed


def test_no_standings_suppresses_nothing():
    assert suppressed_foods(None) == set()
    assert suppressed_foods({}) == set()
