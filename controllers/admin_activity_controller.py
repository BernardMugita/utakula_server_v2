"""Sign-in history and the audit log, as the admin site reads them."""

import csv
import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers import audit
from models.audit_log_model import AuditLogModel
from models.auth_event_model import AuthEventModel
from models.user_model import UserModel
from schemas.admin_schema import AuditPage, AuditRow, AuthEventPage, AuthEventRow

# The file is built in memory, so it has a limit. Past it the caller is told to
# narrow the dates rather than being given part of the log as if it were all.
EXPORT_LIMIT = 20_000

CSV_COLUMNS = ("created_at", "actor_name", "actor_role", "actor_id", "action", "entity_type",
               "entity_label", "entity_id", "changes", "ip_address", "user_agent")


@dataclass
class AuditFilters:
    actor_id: Optional[str] = None
    action: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    search: Optional[str] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = None


def _naive_utc(value: datetime) -> datetime:
    """The database's form: UTC with no offset. A time given without one is taken as UTC."""
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _between(query, column, since: Optional[datetime], until: Optional[datetime]):
    if since is not None:
        query = query.where(column >= _naive_utc(since))
    if until is not None:
        query = query.where(column < _naive_utc(until))
    return query


def _count(db: Session, query) -> int:
    return db.scalar(select(func.count()).select_from(query.subquery())) or 0


def _cell(value) -> str:
    """Text a spreadsheet will not run: names and devices are chosen by users."""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class AdminActivityController:

    def auth_events(self, db: Session, user_id: Optional[str], event: Optional[str],
                    ip_address: Optional[str], since: Optional[datetime], until: Optional[datetime],
                    limit: int, offset: int) -> AuthEventPage:
        query = select(AuthEventModel)
        if user_id:
            query = query.where(AuthEventModel.user_id == user_id)
        if event:
            query = query.where(AuthEventModel.event == event)
        if ip_address:
            query = query.where(AuthEventModel.ip_address == ip_address)
        query = _between(query, AuthEventModel.created_at, since, until)
        rows = db.scalars(query.order_by(AuthEventModel.id.desc()).limit(limit).offset(offset)).all()
        names = dict(db.execute(
            select(UserModel.id, UserModel.username).where(UserModel.id.in_({r.user_id for r in rows if r.user_id}))
        ).all())
        return AuthEventPage(total=_count(db, query), items=[
            AuthEventRow(
                id=r.id, created_at=r.created_at, event=r.event, method=r.method, reason=r.reason,
                user_id=r.user_id, username=names.get(r.user_id),
                ip_address=r.ip_address, user_agent=r.user_agent,
            ) for r in rows
        ])

    def _audit_query(self, filters: AuditFilters):
        query = select(AuditLogModel)
        for column, value in (
            (AuditLogModel.actor_id, filters.actor_id),
            (AuditLogModel.action, filters.action),
            (AuditLogModel.entity_type, filters.entity_type),
            (AuditLogModel.entity_id, filters.entity_id),
        ):
            if value:
                query = query.where(column == value)
        if filters.search and filters.search.strip():
            query = query.where(AuditLogModel.entity_label.icontains(filters.search.strip(), autoescape=True))
        return _between(query, AuditLogModel.created_at, filters.since, filters.until)

    def audit_log(self, db: Session, filters: AuditFilters, limit: int, offset: int) -> AuditPage:
        query = self._audit_query(filters)
        rows = db.scalars(query.order_by(AuditLogModel.id.desc()).limit(limit).offset(offset))
        return AuditPage(total=_count(db, query), items=[
            AuditRow.model_validate(r, from_attributes=True) for r in rows
        ])

    def export_csv(self, db: Session, filters: AuditFilters) -> str:
        query = self._audit_query(filters)
        total = _count(db, query)
        if total > EXPORT_LIMIT:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"That is {total} rows; the most in one file is {EXPORT_LIMIT}. Choose a shorter period.",
            )
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(CSV_COLUMNS)
        for row in db.scalars(query.order_by(AuditLogModel.id.desc())):
            values = {name: getattr(row, name) for name in CSV_COLUMNS}
            values["created_at"] = f"{row.created_at.isoformat()}Z"
            values["changes"] = json.dumps(row.changes, ensure_ascii=False)
            writer.writerow(_cell(values[name]) for name in CSV_COLUMNS)
        audit.record(
            db, audit.Action.EXPORT, "audit_log",
            details={**{k: v for k, v in vars(filters).items() if v}, "rows": total},
        )
        return out.getvalue()
