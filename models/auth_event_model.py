"""Sign-ins and account events: one row each time, never edited.

Someone signing in, failing to, signing up, resetting a password or deleting
their account. A failed attempt on a name that matches nobody is kept without
the name that was typed: people type passwords into that box by mistake.

Rows are removed after AUTH_EVENT_RETENTION_DAYS; see
controllers.helpers.auth_events.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class AuthEventModel(Base):
    __tablename__ = "auth_events"
    __table_args__ = (
        Index("idx_auth_events_user_created", "user_id", "created_at"),
        Index("idx_auth_events_created", "created_at"),
    )

    # Counts up, so rows written in the same second still have an order.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True, name="auth_event_id")
    # Null when the attempt matched no account. Cascades: a deleted account
    # takes its sign-in history with it.
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=True
    )
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    method: Mapped[str] = mapped_column(String(20), nullable=True)
    reason: Mapped[str] = mapped_column(String(40), nullable=True)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
