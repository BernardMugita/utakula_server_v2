import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class AlertModel(Base):
    """One entry in a user's in-app inbox.

    A push is gone once it is dismissed or missed; an alert stays until it is
    read, and an invite stays answerable from it. Every push about something a
    user may need to act on is written here first — see
    ``controllers.helpers.alerts.notify``.

    Not to be confused with ``notifications``, which holds meal reminder
    settings.
    """

    __tablename__ = 'alerts'

    __table_args__ = (
        # The inbox and the badge both read "this user's, newest first".
        Index("ix_alerts_user_created", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='alert_id'
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )
    alert_type: Mapped[str] = mapped_column(
        String(30), nullable=False, comment="utils.enums.AlertType value"
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict,
        comment="What the app needs to act: meal_plan_id, share_id, ..."
    )
    read_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    acted_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=True,
        comment="When the alert's action (accept, decline) was taken, so it is not offered twice"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
