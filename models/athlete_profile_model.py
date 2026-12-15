import uuid
from datetime import datetime, time
from typing import Optional
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Time, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from models.models import Base

class AthleteProfileModel(Base):
    """Athlete-0 training focus, session preferences, and health inputs.

    The health fields duplicate what the meal plan dialog collects per
    request, and that is deliberate for now: a blend is prescribed from the
    home screen with no dialog in front of it, so the server needs its own
    copy. Filtering an allergen cannot depend on the client remembering to
    send it — a forgetful client would otherwise be served groundnuts.
    """
    __tablename__ = 'athlete_profiles'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='athlete_profile_id'
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        unique=True
    )
    training_focus: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="general",
        comment="endurance | strength | team_sport | general"
    )
    sessions_per_week: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3
    )
    typical_session_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=60
    )
    preferred_slots: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=["pre", "post"]
    )
    body_goal: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="MAINTENANCE",
        server_default=text("'MAINTENANCE'"),
        comment="BodyGoal name: WEIGHT_LOSS | MUSCLE_GAIN | MAINTENANCE"
    )
    allergies: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="FoodAllergy values the blend must not contain"
    )
    medical_conditions: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="MedicalDietaryCondition values gating what may be prescribed"
    )
    dietary_restrictions: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="DietaryRestriction values driving ingredient swaps"
    )
    # When the athlete usually starts training, Nairobi time. Blend reminders
    # are timed off it; without it none are sent.
    training_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    # TrainingDay values. Empty means "any day": reminders then run every day
    # until the week's target is met.
    training_days: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    blend_reminders_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        nullable=False
    )

    user = relationship("UserModel")
