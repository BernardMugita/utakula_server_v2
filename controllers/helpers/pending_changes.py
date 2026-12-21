"""Changes the assistant has offered and not yet been told to make.

The model is asked to check with the user before it touches a meal plan, but
asking is not a guarantee. This is: an offer records the message it was made
in, and is only handed back in a later one, so there is always something the
user said in between.
"""

import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from models.chat_model import ChatPendingChangeModel

SAVE_PLAN = "save_plan"
SWAP_FOOD = "swap_food"

# After this a "yes" is probably about something else.
LASTS = timedelta(hours=1)


def offer(
    db: Session, user_id: str, turn_id: str, kind: str, summary: str, details: dict
) -> ChatPendingChangeModel:
    """Replace whatever was on offer with this."""
    change = db.merge(ChatPendingChangeModel(
        user_id=str(user_id), change_id=str(uuid.uuid4()), turn_id=turn_id, kind=kind,
        summary=summary[:255], details=details, created_at=datetime.utcnow(),
    ))
    db.commit()
    return change


def waiting(db: Session, user_id: str) -> Optional[ChatPendingChangeModel]:
    change = db.get(ChatPendingChangeModel, str(user_id))
    if change is None or change.created_at < datetime.utcnow() - LASTS:
        return None
    return change


def withdraw(db: Session, user_id: str) -> None:
    db.query(ChatPendingChangeModel).filter(ChatPendingChangeModel.user_id == str(user_id)).delete()
    db.commit()
