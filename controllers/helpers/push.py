"""One push notification to one user's device, best effort.

A push is a courtesy on top of something that has already happened: a payment
settled, an order dispatched. It must never be the reason that thing fails, so
every error is logged and swallowed, and the caller learns only whether the
message was handed to Firebase.
"""

import logging
from typing import Dict, Optional

from firebase_admin import messaging
from sqlalchemy.orm import Session

from models.user_model import UserModel

logger = logging.getLogger(__name__)


def send_push(
    db: Session,
    user_id: str,
    title: str,
    body: str,
    data: Optional[Dict[str, str]] = None,
) -> bool:
    try:
        user = db.get(UserModel, str(user_id))
        if user is None or not user.device_token:
            logger.info("No device for user %s; push '%s' not sent", user_id, title)
            return False
        if user.suspended_at is not None:
            logger.info("User %s is suspended; push '%s' not sent", user_id, title)
            return False

        messaging.send(messaging.Message(
            notification=messaging.Notification(title=title, body=body),
            # FCM data values must be strings.
            data={k: str(v) for k, v in (data or {}).items()},
            token=user.device_token.strip(),
        ))
        return True
    except Exception:
        logger.warning("Push '%s' to user %s failed", title, user_id, exc_info=True)
        return False
