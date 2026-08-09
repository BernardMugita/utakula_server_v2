"""Recording what users do with the food we suggest, and reading it back.

The signal that matters most costs the client nothing: when someone edits a
generated plan, the foods they took out are a judgement and the ones they left
are a weak endorsement. Capturing that on save means the model learns from
ordinary use rather than waiting for anyone to rate anything.
"""

import logging
import uuid
from typing import Dict, Iterable, List

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.food_feedback_model import FeedbackSignal, FoodFeedbackModel

logger = logging.getLogger(__name__)


def food_ids_in_plan(days: Iterable) -> set:
    """Every food referenced by a plan payload, as strings."""
    found = set()

    for day in days or []:
        meals = (day.get("meal_plan") if isinstance(day, dict) else None) or {}
        for items in meals.values():
            for item in items or []:
                food_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
                if food_id:
                    found.add(str(food_id))

    return found


def diff_signals(before: set, after: set) -> List[tuple]:
    """Compare a plan before and after an edit.

    A food that disappeared was rejected; one that survived was tolerated.
    Additions say nothing about the suggestion — the user chose them
    themselves — so they are not recorded as feedback about our ranking.
    """
    return (
        [(food_id, FeedbackSignal.REMOVED) for food_id in sorted(before - after)]
        + [(food_id, FeedbackSignal.KEPT) for food_id in sorted(before & after)]
    )


def record_signals(db: Session, user_id: str, signals: List[tuple]) -> int:
    """Append observations. Never raises into the caller's flow.

    Feedback is a side effect of saving a plan; losing a signal is a shame but
    failing the user's save because of it would be worse.
    """
    if not signals:
        return 0

    try:
        for food_id, signal in signals:
            db.add(FoodFeedbackModel(
                id=str(uuid.uuid4()),
                user_id=user_id,
                food_id=food_id,
                signal=signal,
            ))
        db.flush()
        return len(signals)
    except Exception:
        logger.exception("Could not record food feedback for user %s", user_id)
        return 0


def standings_for(db: Session, user_id: str) -> Dict[str, Dict[str, int]]:
    """Signal counts per food for one user: {food_id: {signal: count}}.

    One grouped query rather than a lookup per candidate, since the generator
    scores every eligible food in the library for every slot.
    """
    rows = (
        db.query(
            FoodFeedbackModel.food_id,
            FoodFeedbackModel.signal,
            func.count(FoodFeedbackModel.id),
        )
        .filter(FoodFeedbackModel.user_id == user_id)
        .group_by(FoodFeedbackModel.food_id, FoodFeedbackModel.signal)
        .all()
    )

    standings: Dict[str, Dict[str, int]] = {}
    for food_id, signal, count in rows:
        standings.setdefault(str(food_id), {})[signal] = count

    return standings
