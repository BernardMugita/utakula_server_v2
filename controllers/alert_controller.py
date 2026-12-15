"""The in-app inbox behind the bell on the dashboard.

Every query is scoped to the caller: an alert id belonging to someone else is
treated exactly like one that does not exist.
"""

import logging
from datetime import datetime

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from models.alert_model import AlertModel
from schemas.alert_schema import (
    AlertListRequest,
    AlertListResponse,
    AlertMarkReadRequest,
    AlertRead,
    UnreadCount,
    UnreadCountResponse,
)

logger = logging.getLogger(__name__)


class AlertController:
    def list_alerts(self, db: Session, request: AlertListRequest, current_user: dict):
        try:
            query = db.query(AlertModel).filter(AlertModel.user_id == current_user["user_id"])
            if request.unread_only:
                query = query.filter(AlertModel.read_at.is_(None))
            if request.before is not None:
                query = query.filter(AlertModel.created_at < request.before)

            alerts = (
                query.order_by(AlertModel.created_at.desc(), AlertModel.id)
                .limit(request.limit)
                .all()
            )
            return AlertListResponse(
                status="success",
                message=f"{len(alerts)} alerts",
                payload=[AlertRead.model_validate(alert) for alert in alerts],
            )
        except Exception:
            logger.exception("Error listing alerts")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=AlertListResponse(
                    status="error", message="Could not load your alerts", payload=""
                ).model_dump(),
            )

    def unread_count(self, db: Session, current_user: dict):
        try:
            unread = db.query(AlertModel).filter(
                AlertModel.user_id == current_user["user_id"],
                AlertModel.read_at.is_(None),
            ).count()
            return UnreadCountResponse(
                status="success", message="Unread alerts", payload=UnreadCount(unread=unread)
            )
        except Exception:
            logger.exception("Error counting alerts")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=UnreadCountResponse(
                    status="error", message="Could not count your alerts", payload=""
                ).model_dump(),
            )

    def mark_read(self, db: Session, request: AlertMarkReadRequest, current_user: dict):
        return self._mark(
            db,
            current_user,
            AlertModel.id.in_(request.alert_ids),
        )

    def mark_all_read(self, db: Session, current_user: dict):
        return self._mark(db, current_user)

    def _mark(self, db: Session, current_user: dict, *criteria):
        try:
            now = datetime.utcnow()
            alerts = db.query(AlertModel).filter(
                AlertModel.user_id == current_user["user_id"],
                AlertModel.read_at.is_(None),
                *criteria,
            ).all()
            for alert in alerts:
                alert.read_at = now
            db.commit()

            for alert in alerts:
                db.refresh(alert)
            return AlertListResponse(
                status="success",
                message=f"{len(alerts)} marked read",
                payload=[AlertRead.model_validate(alert) for alert in alerts],
            )
        except Exception:
            db.rollback()
            logger.exception("Error marking alerts read")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=AlertListResponse(
                    status="error", message="Could not update your alerts", payload=""
                ).model_dump(),
            )
