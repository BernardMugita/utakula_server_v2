"""What the API accepts at its edge.

The dosing helper was taught to accept any spelling of a body goal, but the
request schema still typed the field as `BodyGoal` — and Pydantic validates an
enum against its *values*. `BodyGoal.MUSCLE_GAIN` has the value "Muscle Gain",
while the app, the meal plan controller and every test use the name
"MUSCLE_GAIN". So a correct request was rejected with a 422 before the
normaliser it was written for ever ran. Normalising in one layer and
validating in another is the shape of that bug; these tests pin the edge.
"""

import pytest
from pydantic import ValidationError

from schemas.athlete_schema import AthleteProfileSaveRequest, BlendLogAddRequest
from utils.enums import BodyGoal


def save_request(**overrides):
    payload = {
        "training_focus": "strength",
        "sessions_per_week": 4,
        "typical_session_minutes": 60,
        "preferred_slots": ["pre", "post"],
        "body_goal": "MUSCLE_GAIN",
    }
    payload.update(overrides)
    return AthleteProfileSaveRequest(**payload)


# ── body goal ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "sent,expected",
    [
        # What the Flutter client actually sends.
        ("MUSCLE_GAIN", "MUSCLE_GAIN"),
        ("WEIGHT_LOSS", "WEIGHT_LOSS"),
        ("MAINTENANCE", "MAINTENANCE"),
        # The enum's own values, which is what Pydantic used to demand.
        ("Muscle Gain", "MUSCLE_GAIN"),
        ("Weight Loss", "WEIGHT_LOSS"),
        # Casing and spacing nobody promised.
        ("muscle_gain", "MUSCLE_GAIN"),
        ("weight loss", "WEIGHT_LOSS"),
    ],
)
def test_a_body_goal_is_accepted_however_it_is_spelled(sent, expected):
    assert save_request(body_goal=sent).body_goal == expected


def test_every_goal_is_accepted_in_both_spellings():
    for goal in BodyGoal:
        assert save_request(body_goal=goal.name).body_goal == goal.name
        assert save_request(body_goal=goal.value).body_goal == goal.name


def test_the_stored_goal_is_always_the_canonical_name():
    """What lands in the column has to match what the selection matrix keys
    on, or two of the five blends become unreachable again."""
    stored = save_request(body_goal="Muscle Gain").body_goal

    assert stored in {goal.name for goal in BodyGoal}


def test_an_unknown_goal_is_refused_rather_than_defaulted():
    # At the edge a typo should be reported. Silently becoming Maintenance is
    # how someone ends up on the wrong blend without being told.
    with pytest.raises(ValidationError):
        save_request(body_goal="bulking")


def test_a_missing_goal_falls_back_to_maintenance():
    request = AthleteProfileSaveRequest(training_focus="general")

    assert request.body_goal == BodyGoal.MAINTENANCE.name


# ── the other health inputs already agree on their spelling ───────────────────

def test_health_inputs_take_the_values_the_client_sends():
    request = save_request(
        allergies=["peanuts", "dairy"],
        medical_conditions=["kidney_disease"],
        dietary_restrictions=["dairy_free"],
    )

    assert [a.value for a in request.allergies] == ["peanuts", "dairy"]
    assert [c.value for c in request.medical_conditions] == ["kidney_disease"]
    assert [r.value for r in request.dietary_restrictions] == ["dairy_free"]


@pytest.mark.parametrize(
    "field,bad_value",
    [
        ("allergies", ["gluten-free"]),
        ("medical_conditions", ["kidney disease"]),
        ("dietary_restrictions", ["no_dairy"]),
        ("training_focus", "powerlifting"),
        ("preferred_slots", ["during"]),
    ],
)
def test_an_unrecognised_health_input_is_refused(field, bad_value):
    with pytest.raises(ValidationError):
        save_request(**{field: bad_value})


@pytest.mark.parametrize(
    "field,bad_value",
    [
        ("sessions_per_week", 0),
        ("sessions_per_week", 15),
        ("typical_session_minutes", 10),
        ("typical_session_minutes", 400),
    ],
)
def test_implausible_training_volumes_are_refused(field, bad_value):
    with pytest.raises(ValidationError):
        save_request(**{field: bad_value})


def test_the_profile_defaults_to_wanting_both_slots():
    request = AthleteProfileSaveRequest(training_focus="general")

    assert [slot.value for slot in request.preferred_slots] == ["pre", "post"]


# ── logging ───────────────────────────────────────────────────────────────────

def test_a_log_request_carries_no_serving_size():
    """The serving is re-derived server side, so the ledger cannot be talked
    down by a client claiming it drank less than it was given."""
    request = BlendLogAddRequest(blend_food_id="blend-1", slot="post")

    assert not hasattr(request, "scale")
