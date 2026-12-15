import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base
from utils.enums import ShareRole, ShareStatus


class MealPlanShareModel(Base):
    """One person's access to someone else's meal plan.

    Replaces the ``members`` JSON on ``meal_plan``, which could only say who was
    in — not whether they had agreed to be, what they could do, or when they
    left. The JSON is kept in step with the accepted shares for one release so
    older app builds still see their shared plans.

    A person appears once per plan. Being invited again after declining or
    leaving reopens the same row rather than adding a second.
    """

    __tablename__ = 'meal_plan_shares'

    __table_args__ = (
        UniqueConstraint("meal_plan_id", "user_id", name="uq_meal_plan_share_member"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='share_id'
    )
    meal_plan_id: Mapped[str] = mapped_column(
        ForeignKey("meal_plan.meal_plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="The member, not the owner"
    )
    invited_by: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )
    role: Mapped[str] = mapped_column(
        String(10), nullable=False, default=ShareRole.VIEWER.value,
        comment="viewer | editor; the owner turns editing on per member"
    )
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, default=ShareStatus.PENDING.value,
        comment="pending | accepted | declined | revoked | left | expired"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
    responded_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=True,
        comment="When an unanswered invite lapses; null once answered"
    )

    meal_plan = relationship("MealPlanModel")
    member = relationship("UserModel", foreign_keys=[user_id])
