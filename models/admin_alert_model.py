"""Something an admin should look at: a run of failed sign-ins, a payment gone wrong.

One list shared by every admin, written by controllers.helpers.admin_alerts. Not
``alerts``, which is each customer's own inbox.
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class AdminAlertModel(Base):
    __tablename__ = "admin_alerts"
    __table_args__ = (
        Index("idx_admin_alerts_key", "alert_key"),
        Index("idx_admin_alerts_open", "resolved_at", "last_seen_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, name="admin_alert_id")
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    # What it is about, e.g. "failed_logins:<user id>". Not unique: the same
    # thing happening again after it was dealt with is a new alert.
    key: Mapped[str] = mapped_column(String(120), nullable=False, name="alert_key")
    severity: Mapped[str] = mapped_column(String(10), nullable=False, comment="urgent | warning")
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    body: Mapped[str] = mapped_column(String(500), nullable=False)
    # The customer it is about, if one. Cascades: a deleted account takes its
    # alerts with it, since they name the person.
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=True
    )
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    times: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="How often it has happened")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    # Resolved with nobody named means the problem cleared up without anyone.
    resolved_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    resolved_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True
    )
