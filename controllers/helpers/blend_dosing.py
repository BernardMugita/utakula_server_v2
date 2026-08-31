import logging
from typing import List, Optional, Tuple

from utils.enums import BodyGoal

logger = logging.getLogger(__name__)

# The reference athlete every blend is authored against.
REFERENCE_WEIGHT_KG = 70.0

# Below 0.60x a serving stops carrying a useful dose; above 1.60x it stops
# being drinkable in one sitting. Both ends are reported to the athlete
# rather than silently applied.
MIN_SCALE = 0.60
MAX_SCALE = 1.60


def clamp(val: float, min_val: float, max_val: float) -> float:
    return max(min_val, min(val, max_val))


def normalize_goal(goal: Optional[str]) -> str:
    """Reduce any spelling of a body goal to its canonical enum *name*.

    The rest of the server keys on `BodyGoal.X.name` ("WEIGHT_LOSS") and the
    Flutter client sends that same form, but `BodyGoal.X.value` is the display
    string ("Weight Loss"). Accept either so a caller cannot silently fall
    through to the default and get the wrong blend.
    """
    if not goal:
        return BodyGoal.MAINTENANCE.name

    candidate = str(goal).strip()
    folded = candidate.replace(" ", "_").upper()

    for member in BodyGoal:
        if folded in (member.name, member.value.replace(" ", "_").upper()):
            return member.name

    logger.warning("Unrecognised body goal %r; defaulting to MAINTENANCE.", goal)
    return BodyGoal.MAINTENANCE.name


class BlendDosing:
    """Selection matrix and serve-time scaling helper for Athlete-0 blends."""

    SESSION_FACTORS = {
        "short": 0.80,   # under 45 min
        "normal": 1.00,  # 45-90 min
        "long": 1.25,    # over 90 min
    }

    GOAL_FACTORS = {
        BodyGoal.WEIGHT_LOSS.name: 0.85,
        BodyGoal.MAINTENANCE.name: 1.00,
        BodyGoal.MUSCLE_GAIN.name: 1.15,
    }

    # (slot, training_focus, body_goal) -> blend name, first match wins.
    # '*' matches any value. A None blend name is a deliberate refusal, not a
    # gap: drinking calories before a session undoes the deficit it is meant
    # to create, so a Weight Loss athlete gets water and an explanation.
    SELECTION_RULES: List[Tuple[str, str, str, Optional[str]]] = [
        # Pre-workout
        ("pre", "*", BodyGoal.WEIGHT_LOSS.name, None),
        ("pre", "endurance", "*", "Mwendo"),
        ("pre", "*", "*", "Kiini"),
        # Post-workout
        ("post", "*", BodyGoal.WEIGHT_LOSS.name, "Mizani"),
        ("post", "*", BodyGoal.MUSCLE_GAIN.name, "Nguvu"),
        ("post", "endurance", "*", "Safari"),
        ("post", "*", "*", "Kiini"),
    ]

    NO_PRE_WORKOUT_MESSAGE = (
        "Pre-session fuelling is skipped on a weight-loss goal so the deficit holds. "
        "Drink water before you train, and log your recovery blend afterwards."
    )

    @classmethod
    def select_blend_name(
        cls, slot: str, training_focus: str, body_goal: str
    ) -> Optional[str]:
        """Select the blend for a (slot, focus, goal) triple.

        Returns the blend name, or None when the correct answer is to
        prescribe nothing at all.
        """
        goal = normalize_goal(body_goal)
        focus = (training_focus or "general").strip().lower()
        slot = (slot or "post").strip().lower()

        for s_rule, f_rule, g_rule, blend_name in cls.SELECTION_RULES:
            if s_rule != "*" and s_rule != slot:
                continue
            if f_rule != "*" and f_rule != focus:
                continue
            if g_rule != "*" and g_rule != goal:
                continue
            return blend_name

        return "Kiini"

    @classmethod
    def compute_scaling_factor(
        cls,
        weight_kg: float,
        session_duration: str = "normal",
        body_goal: str = BodyGoal.MAINTENANCE.name,
    ) -> Tuple[float, Optional[str]]:
        """Scale a 70 kg reference serving to this athlete, this session.

        Returns (scale, warning) where warning is set only when the raw figure
        had to be clamped, so the UI can say why the glass is not bigger.
        """
        s_factor = cls.SESSION_FACTORS.get(
            (session_duration or "normal").strip().lower(), 1.00
        )
        g_factor = cls.GOAL_FACTORS.get(normalize_goal(body_goal), 1.00)

        raw_scale = (max(weight_kg, 1.0) / REFERENCE_WEIGHT_KG) * s_factor * g_factor
        scale = clamp(raw_scale, MIN_SCALE, MAX_SCALE)

        warning = None
        if raw_scale > MAX_SCALE:
            warning = (
                "Your serving is capped at the largest volume that is drinkable in one "
                "sitting. It covers most of what this session needs — eat a whole-food "
                "meal within the next hour or two to close the gap."
            )
        elif raw_scale < MIN_SCALE:
            warning = (
                "Your serving is held at the smallest useful dose, so it carries a bit "
                "more than your body weight alone would suggest."
            )

        return round(scale, 2), warning
