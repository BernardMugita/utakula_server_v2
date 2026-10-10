"""Telling a user something they may need to come back to.

``notify`` writes the alert to the inbox, commits it, then pushes. The order is
the point: a push is best effort (``push.send_push`` swallows every failure),
so the inbox is what guarantees the message arrives. A user who had
notifications off, or no device registered, still finds the invite waiting
behind the bell.

The push carries ``kind: "alert"`` and the alert's id and type, which the app
uses to refresh its badge and open the inbox when tapped.
"""

import logging
from datetime import datetime
from typing import Dict, Iterable, Optional

from sqlalchemy.orm import Session

from controllers.helpers import push
from models.alert_model import AlertModel
from utils.enums import AlertType

logger = logging.getLogger(__name__)


def notify(
    db: Session,
    user_id: str,
    alert_type: AlertType,
    title: str,
    body: str,
    data: Optional[Dict[str, str]] = None,
    send_push: bool = True,
) -> AlertModel:
    """Record an alert for ``user_id`` and push it. Commits."""
    alert = AlertModel(
        user_id=str(user_id),
        alert_type=alert_type.value,
        title=title,
        body=body,
        data=dict(data or {}),
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)

    if send_push:
        push.send_push(db, user_id, title, body, {
            "kind": "alert",
            "alert_id": alert.id,
            "alert_type": alert.alert_type,
            **(data or {}),
        })
    return alert


def mark_acted(db: Session, user_id: str, alert_type: AlertType, **match: str) -> int:
    """Close the alerts whose action has now been taken, wherever it was taken.

    An invite can be accepted from the inbox or from the sharing screen; either
    way the inbox card must stop offering the buttons. ``match`` names the
    ``data`` keys that identify the alert, e.g. ``share_id=...``. Does not
    commit, so it lands with the action itself.
    """
    now = datetime.utcnow()
    closed = 0
    for alert in open_alerts(db, user_id, alert_type):
        if all(str((alert.data or {}).get(key)) == str(value) for key, value in match.items()):
            alert.acted_at = now
            alert.read_at = alert.read_at or now
            closed += 1
    return closed


def open_alerts(db: Session, user_id: str, alert_type: AlertType) -> Iterable[AlertModel]:
    # Filtered on the JSON in Python: JSON path queries differ between MySQL and
    # the SQLite the tests run on, and one user's open alerts of one type is a
    # handful of rows.
    return db.query(AlertModel).filter(
        AlertModel.user_id == str(user_id),
        AlertModel.alert_type == alert_type.value,
        AlertModel.acted_at.is_(None),
    ).all()
