import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base


class FeedbackSignal:
    """What a user did with a food that was suggested to them."""

    KEPT = "kept"        # survived an edit — a weak positive
    REMOVED = "removed"  # taken out of a plan and not replaced in kind
    SWAPPED = "swapped"  # replaced by another food in the same role
    DISLIKED = "disliked"  # said so explicitly — the strongest negative


class FoodFeedbackModel(Base):
    """One observation about one food, for one user.

    Append-only. Storing events rather than a running score means the weighting
    can be retuned later without having lost the underlying evidence, and a
    signal can be aged out rather than being baked irreversibly into a total.
    """

    __tablename__ = 'food_feedback'

    # Affinity is read per user across many foods on every generation, so the
    # lookup is by user first.
    __table_args__ = (
        Index("idx_food_feedback_user_food", "user_id", "food_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='feedback_id'
    )

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )

    # Cascades: feedback about a food that no longer exists is noise.
    food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="CASCADE"),
        nullable=False
    )

    signal: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        comment="kept | removed | swapped | disliked"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )

    food = relationship("FoodModel")
