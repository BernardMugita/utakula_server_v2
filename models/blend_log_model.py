import uuid
from datetime import datetime
from sqlalchemy import DateTime, Float, ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from models.models import Base

class BlendLogModel(Base):
    """Ledger for consumed Athlete-0 blends.

    Snapshots the calories and macros at log time so future recipe edits
    do not retroactively alter historic nutrition logs.
    """
    __tablename__ = 'blend_logs'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='blend_log_id'
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False
    )
    blend_food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="RESTRICT"),
        nullable=False
    )
    slot: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        comment="pre | post"
    )
    scale: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=1.0,
        comment="Scaling factor applied to base reference blend"
    )
    consumed_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )
    kcal: Mapped[float] = mapped_column(Float, nullable=False)
    protein_g: Mapped[float] = mapped_column(Float, nullable=False)
    carbs_g: Mapped[float] = mapped_column(Float, nullable=False)
    fat_g: Mapped[float] = mapped_column(Float, nullable=False)
    fiber_g: Mapped[float] = mapped_column(Float, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )

    user = relationship("UserModel")
    blend = relationship("FoodModel")
