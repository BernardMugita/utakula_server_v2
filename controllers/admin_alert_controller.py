"""The admin site's list of alerts (controllers.helpers.admin_alerts finds them)."""

from datetime import datetime
from typing import List

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers.admin_alerts import URGENT
from models.admin_alert_model import AdminAlertModel
from models.user_model import UserModel
from schemas.admin_schema import AdminAlertCount, AdminAlertPage, AdminAlertRow

OPEN = AdminAlertModel.resolved_at.is_(None)
IS_URGENT = AdminAlertModel.severity == URGENT


class AdminAlertController:

    def _rows(self, db: Session, alerts: List[AdminAlertModel]) -> List[AdminAlertRow]:
        ids = {i for a in alerts for i in (a.user_id, a.resolved_by, a.details.get("actor_id")) if i}
        names = dict(db.execute(select(UserModel.id, UserModel.username).where(UserModel.id.in_(ids))).all())
        return [
            AdminAlertRow(
                id=a.id, kind=a.kind, severity=a.severity, title=a.title, body=a.body, times=a.times,
                first_seen_at=a.first_seen_at, last_seen_at=a.last_seen_at,
                user_id=a.user_id, username=names.get(a.user_id),
                actor_name=names.get(a.details.get("actor_id")), ip_address=a.details.get("ip_address"),
                resolved_at=a.resolved_at, resolved_by=names.get(a.resolved_by),
            ) for a in alerts
        ]

    def list_alerts(self, db: Session, resolved: bool, limit: int, offset: int) -> AdminAlertPage:
        where = ~OPEN if resolved else OPEN
        order = (
            (AdminAlertModel.resolved_at.desc(),) if resolved
            else (IS_URGENT.desc(), AdminAlertModel.last_seen_at.desc())
        )
        alerts = db.scalars(
            select(AdminAlertModel).where(where).order_by(*order, AdminAlertModel.id.desc())
            .limit(limit).offset(offset)
        ).all()
        total = db.scalar(select(func.count()).select_from(AdminAlertModel).where(where)) or 0
        return AdminAlertPage(total=total, items=self._rows(db, alerts))

    def count(self, db: Session) -> AdminAlertCount:
        counts = dict(db.execute(
            select(AdminAlertModel.severity, func.count()).where(OPEN).group_by(AdminAlertModel.severity)
        ).all())
        return AdminAlertCount(open=sum(counts.values()), urgent=counts.get(URGENT, 0))

    def _get(self, db: Session, alert_id: int) -> AdminAlertModel:
        alert = db.get(AdminAlertModel, alert_id)
        if alert is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Alert not found")
        return alert

    def resolve(self, db: Session, alert_id: int, current_user: dict) -> AdminAlertRow:
        alert = self._get(db, alert_id)
        if alert.resolved_at is None:  # whoever got there first keeps the credit
            alert.resolved_at = datetime.utcnow()
            alert.resolved_by = current_user["user_id"]
            db.commit()
        return self._rows(db, [alert])[0]

    def reopen(self, db: Session, alert_id: int) -> AdminAlertRow:
        alert = self._get(db, alert_id)
        alert.resolved_at = alert.resolved_by = None
        db.commit()
        return self._rows(db, [alert])[0]
