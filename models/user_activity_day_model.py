"""One row per person per day they used Utakula.

``users.last_active_at`` is overwritten each time, so it cannot say who was
active last Tuesday. These rows can: daily, weekly and monthly active users and
retention are all counts over them.
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class UserActivityDayModel(Base):
    __tablename__ = "user_activity_days"
    # The key finds one person's days; this finds everyone's on a day.
    __table_args__ = (Index("idx_user_activity_days_day", "day"),)

    # Cascades: a deleted account takes its activity with it.
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True
    )
    # The day in Nairobi. By UTC, anyone up after midnight would count on the
    # day before until 3 am.
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    # UTC, like every other time. Accurate to a few minutes.
    first_active_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_active_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
