"""Counting what the assistant uses, one turn at a time.

The chat turn opens a meter; every model call made while answering it — the
conversation model's rounds and the recipe model's call from inside a tool —
adds its token counts to that meter, wherever in the code the call is made.
The turn then writes one row. A call made outside a turn counts nothing.

Recording never gets in the way of the answer: a failure to write the row is
logged and dropped, and the user still gets their reply.
"""

import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from models.ai_usage_model import AiUsageModel

logger = logging.getLogger(__name__)


@dataclass
class UsageMeter:
    requests: int = 0
    recipe_requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


_current: ContextVar[Optional[UsageMeter]] = ContextVar("ai_usage_meter", default=None)


def start() -> UsageMeter:
    meter = UsageMeter()
    _current.set(meter)
    return meter


def count(response, recipe: bool = False) -> None:
    """Add one model response to the current turn's meter, if there is one."""
    meter = _current.get()
    if meter is None:
        return
    if recipe:
        meter.recipe_requests += 1
    else:
        meter.requests += 1
    usage = getattr(response, "usage", None)
    meter.prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
    meter.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)


def record(db: Session, user_id: str, model: str, meter: UsageMeter, actions: int, ok: bool) -> None:
    """Write the turn's row. Never raises."""
    _current.set(None)
    if meter.requests == 0 and meter.recipe_requests == 0:
        return  # nothing reached the model: nothing was used
    try:
        db.add(AiUsageModel(
            user_id=str(user_id),
            model=model,
            requests=meter.requests,
            recipe_requests=meter.recipe_requests,
            prompt_tokens=meter.prompt_tokens,
            completion_tokens=meter.completion_tokens,
            actions=actions,
            ok=ok,
        ))
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Could not record AI usage for %s", user_id, exc_info=True)
