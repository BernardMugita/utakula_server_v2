import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base


class PantryItemModel(Base):
    """What a user actually has at home.

    Follows the same discipline as the meal plan tables: a reference to a food
    plus the user's own quantity, embedding no food data. Nutrition is read live
    from `foods`, so correcting a food's calories corrects every pantry
    calculation rather than leaving a stale copy behind.
    """

    __tablename__ = 'pantry_items'

    # One row per food per user. Buying more rice tops up the existing row
    # rather than creating a second one the ledger would have to sum.
    __table_args__ = (
        UniqueConstraint("user_id", "food_id", name="uq_pantry_user_food"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='pantry_item_id'
    )

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )

    # CASCADE rather than the RESTRICT used on meal plans: a saved plan is a
    # historical record worth protecting, but a pantry is current state, so
    # removing a food from the library should simply remove it from pantries.
    food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="CASCADE"),
        nullable=False
    )

    quantity_grams: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        comment="Stock on hand in grams; the ledger decrements against this"
    )

    # What the user counts in — "2 bunches", "1 kg". Display only: every
    # calculation uses quantity_grams so there is one unit in the maths.
    unit: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="g",
        default="g",
        comment="Display unit the user thinks in (g, kg, bunch, piece)"
    )

    purchased_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=True,
        comment="Drives the waste term: stock near expiry is preferred"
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

    food = relationship("FoodModel")
