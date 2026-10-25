import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base


class HouseholdModel(Base):
    """The people an Elite owner plans meals for. One per owner."""

    __tablename__ = 'households'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='household_id'
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        unique=True
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )

    members = relationship(
        "HouseholdMemberModel",
        back_populates="household",
        cascade="all, delete-orphan",
        order_by="HouseholdMemberModel.created_at",
    )


class HouseholdMemberModel(Base):
    """One person the family plan feeds.

    A member may have an account (``linked_user_id``: the owner, or someone on
    the owner's plan) or not — a child usually does not. With an account, the
    calorie target comes from their own profile and their details here stay
    empty: the owner never sees another adult's metrics. Without one, the
    owner enters what the target needs, having confirmed they may
    (``consented_at``).
    """

    __tablename__ = 'household_members'

    __table_args__ = (
        UniqueConstraint("household_id", "linked_user_id", name="uq_household_member_account"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='household_member_id'
    )
    household_id: Mapped[str] = mapped_column(
        ForeignKey("households.household_id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    linked_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True
    )
    display_name: Mapped[str] = mapped_column(String(50), nullable=False)
    age: Mapped[int] = mapped_column(Integer, nullable=True)
    sex: Mapped[str] = mapped_column(String(10), nullable=True, comment="'male' or 'female'")
    weight_kg: Mapped[float] = mapped_column(Float, nullable=True)
    height_cm: Mapped[float] = mapped_column(Float, nullable=True)
    activity_level: Mapped[str] = mapped_column(String(20), nullable=False, default="sedentary")
    body_goal: Mapped[str] = mapped_column(String(20), nullable=False, default="MAINTENANCE")
    tdee: Mapped[float] = mapped_column(
        Float, nullable=True,
        comment="Daily energy need entered directly; wins over any calculation"
    )
    allergies: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    dietary_restrictions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    medical_conditions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    consented_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=True,
        comment="When the owner confirmed they may enter this person's details"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )

    household = relationship("HouseholdModel", back_populates="members")
