"""What one person must not, or does not, eat.

Free for everyone, and the only place it is kept: the meal planner, the
assistant, family plans and Athlete-0 all read it here. It was once part of the
Athlete-0 profile, so only Elite subscribers could save an allergy.

Health information: shown to the person it is about and never to an admin.
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class DietaryProfileModel(Base):
    __tablename__ = "dietary_profiles"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True
    )
    allergies: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, comment="FoodAllergy values"
    )
    dietary_restrictions: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, comment="DietaryRestriction values"
    )
    medical_conditions: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, comment="MedicalDietaryCondition values"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
