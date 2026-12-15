import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class BlendNotificationLogModel(Base):
    """One row per Athlete-0 push that has been claimed for sending.

    The unique key is what makes a reminder fire once. The sweep runs on every
    worker process, and a restart can replay a window. Whichever insert wins
    sends, and the others hit the constraint and stay quiet.

    ``dedupe_key`` says which occurrence this is: ``2026-10-05:pre`` for a
    reminder, ``2026-W41`` for a weekly streak message, an order id for an
    order event.
    """

    __tablename__ = 'blend_notification_log'

    __table_args__ = (
        UniqueConstraint("user_id", "kind", "dedupe_key", name="uq_blend_notification_once"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='blend_notification_id'
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(80), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
