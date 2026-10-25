import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class MealPlanInviteLinkModel(Base):
    """A one-use invite to a meal plan, carried by a code instead of an email.

    An email invite needs the person to have an account already, and checking
    an address tells the owner whether it has one. A code needs neither: it
    goes out as a link or a QR code, works for someone who has not signed up
    yet, and is claimed by whoever opens it once they are signed in.

    It does not hold a seat. A seat is taken when the code is claimed, and a
    claim on a full plan is refused, so a handful of links lying around cannot
    push an owner over their limit.
    """

    __tablename__ = 'meal_plan_invite_links'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        name='link_id'
    )
    meal_plan_id: Mapped[str] = mapped_column(
        ForeignKey("meal_plan.meal_plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    code: Mapped[str] = mapped_column(
        String(12), nullable=False, unique=True,
        comment="What the link and QR code carry; upper case, no lookalike characters"
    )
    created_by: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    claimed_by: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True
    )
    claimed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
