"""Which blend, and how much of it.

Two failures this file exists to catch. The first is a blend nobody can reach:
the selection matrix keyed on one spelling of a body goal while the client
sent another, so two of the five blends were unreachable and every athlete got
the maintenance one. The second is a serving nobody can drink — scaling is
linear in body weight, and linear runs out.
"""

import pytest

from controllers.helpers.blend_dosing import (
    MAX_SCALE,
    MIN_SCALE,
    BlendDosing,
    normalize_goal,
)
from utils.enums import BodyGoal


# ── a body goal is recognised however it is spelled ───────────────────────────

@pytest.mark.parametrize(
    "stated,expected",
    [
        # What the Flutter client sends.
        ("WEIGHT_LOSS", "WEIGHT_LOSS"),
        ("MUSCLE_GAIN", "MUSCLE_GAIN"),
        # What BodyGoal.value holds.
        ("Weight Loss", "WEIGHT_LOSS"),
        ("Muscle Gain", "MUSCLE_GAIN"),
        # Casing and spacing nobody promised but everybody eventually sends.
        ("weight_loss", "WEIGHT_LOSS"),
        ("maintenance", "MAINTENANCE"),
        # No answer, and a wrong answer, both fall back rather than crash.
        (None, "MAINTENANCE"),
        ("", "MAINTENANCE"),
        ("bulking", "MAINTENANCE"),
    ],
)
def test_goal_spellings_all_reduce_to_the_enum_name(stated, expected):
    assert normalize_goal(stated) == expected


def test_every_goal_survives_a_round_trip():
    for goal in BodyGoal:
        assert normalize_goal(goal.name) == goal.name
        assert normalize_goal(goal.value) == goal.name


# ── the selection matrix reaches every blend ──────────────────────────────────

@pytest.mark.parametrize(
    "slot,focus,goal,expected",
    [
        # Pre-session: endurance gets the fast-emptying carb blend, everyone
        # else the everyday one.
        ("pre", "endurance", "MAINTENANCE", "Mwendo"),
        ("pre", "strength", "MUSCLE_GAIN", "Kiini"),
        ("pre", "team_sport", "MAINTENANCE", "Kiini"),
        ("pre", "general", "MUSCLE_GAIN", "Kiini"),
        # Post-session: the goal decides first, then the training focus.
        ("post", "strength", "WEIGHT_LOSS", "Mizani"),
        ("post", "endurance", "WEIGHT_LOSS", "Mizani"),
        ("post", "endurance", "MUSCLE_GAIN", "Nguvu"),
        ("post", "general", "MUSCLE_GAIN", "Nguvu"),
        ("post", "endurance", "MAINTENANCE", "Safari"),
        ("post", "strength", "MAINTENANCE", "Kiini"),
        ("post", "general", "MAINTENANCE", "Kiini"),
    ],
)
def test_selection_matrix(slot, focus, goal, expected):
    assert BlendDosing.select_blend_name(slot, focus, goal) == expected


def test_no_pre_session_blend_on_a_deficit():
    """Drinking calories before training undoes the deficit they create."""
    for focus in ("endurance", "strength", "team_sport", "general"):
        assert BlendDosing.select_blend_name("pre", focus, "WEIGHT_LOSS") is None


def test_selection_accepts_the_display_spelling_too():
    # The bug this guards: "Weight Loss" fell through to the default and a
    # cutting athlete was prescribed the muscle-gain blend.
    assert BlendDosing.select_blend_name("post", "general", "Weight Loss") == "Mizani"
    assert BlendDosing.select_blend_name("post", "general", "Muscle Gain") == "Nguvu"


def test_all_five_blends_are_reachable():
    reachable = {
        BlendDosing.select_blend_name(slot, focus, goal)
        for slot in ("pre", "post")
        for focus in ("endurance", "strength", "team_sport", "general")
        for goal in (g.name for g in BodyGoal)
    }
    assert {"Mwendo", "Nguvu", "Mizani", "Safari", "Kiini"} <= reachable


# ── scaling ───────────────────────────────────────────────────────────────────

def test_the_reference_athlete_gets_the_recipe_as_authored():
    scale, warning = BlendDosing.compute_scaling_factor(70.0, "normal", "MAINTENANCE")
    assert scale == 1.0
    assert warning is None


@pytest.mark.parametrize(
    "weight,duration,goal,expected",
    [
        # Body weight, straight off the 70 kg reference.
        (35.0, "normal", "MAINTENANCE", 0.60),   # clamped up from 0.50
        (56.0, "normal", "MAINTENANCE", 0.80),
        (84.0, "normal", "MAINTENANCE", 1.20),
        # Session length.
        (70.0, "short", "MAINTENANCE", 0.80),
        (70.0, "long", "MAINTENANCE", 1.25),
        # Goal.
        (70.0, "normal", "WEIGHT_LOSS", 0.85),
        (70.0, "normal", "MUSCLE_GAIN", 1.15),
        # Compounded, then clamped: 95 kg, long session, gaining, would be 1.95.
        (95.0, "long", "MUSCLE_GAIN", MAX_SCALE),
        # An unknown band is treated as normal rather than dropped to zero.
        (70.0, "epic", "MAINTENANCE", 1.00),
    ],
)
def test_scaling_factor(weight, duration, goal, expected):
    scale, _ = BlendDosing.compute_scaling_factor(weight, duration, goal)
    assert scale == pytest.approx(expected, abs=0.01)


@pytest.mark.parametrize(
    "weight,duration,goal",
    [
        (95.0, "long", "MUSCLE_GAIN"),   # over the ceiling
        (35.0, "short", "WEIGHT_LOSS"),  # under the floor
    ],
)
def test_a_clamped_serving_says_so(weight, duration, goal):
    """Silently handing over the wrong volume is the failure mode."""
    scale, warning = BlendDosing.compute_scaling_factor(weight, duration, goal)
    assert MIN_SCALE <= scale <= MAX_SCALE
    assert warning


def test_scaling_never_divides_by_a_missing_weight():
    scale, _ = BlendDosing.compute_scaling_factor(0.0, "normal", "MAINTENANCE")
    assert scale == MIN_SCALE
