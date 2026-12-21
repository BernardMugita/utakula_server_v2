"""What was changed, by whom, when, and what it was before.

Written by controllers.helpers.audit in the same transaction as the change, so
a change and its record are saved together or not at all. Nothing here is a
foreign key: the record has to outlive both the person and the thing.
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class AuditLogModel(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("idx_audit_log_created", "created_at"),
        Index("idx_audit_log_entity", "entity_type", "entity_id"),
        Index("idx_audit_log_actor", "actor_id"),
    )

    # Counts up, so rows written in the same second still have an order.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, name="audit_log_id")
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # As they were at the time; the name is cleared if they delete their account.
    actor_name: Mapped[str] = mapped_column(String(50), nullable=True)
    actor_role: Mapped[str] = mapped_column(String(50), nullable=True)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(40), nullable=True)
    entity_label: Mapped[str] = mapped_column(String(120), nullable=True)
    # {field: {"from": ..., "to": ...}}
    changes: Mapped[dict] = mapped_column(JSON, nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
