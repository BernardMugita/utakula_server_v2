import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class DeliveryHolidayModel(Base):
    """A day with no kit deliveries that the calendar cannot work out itself.

    The statutory holidays with fixed dates, and Easter, are computed in
    ``blend_delivery``. This table holds the rest: the two Idds, which follow
    the moon and are gazetted shortly before, and any one-off holiday the
    government declares.
    """

    __tablename__ = 'delivery_holidays'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='delivery_holiday_id'
    )
    holiday_date: Mapped[date] = mapped_column(Date, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
