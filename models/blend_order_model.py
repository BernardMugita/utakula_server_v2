import uuid
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import JSON, DateTime, Enum as SqlEnum, Float, ForeignKey, Integer, Numeric, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base
from utils.enums import BlendOrderStatus


class BlendOrderModel(Base):
    """One delivered blend kit: a sealed container, one measured dose of the
    shelf-stable ingredients, and a printed instruction card.

    Everything the packer and the customer need is snapshotted at order time —
    the dose was sized for the customer's weight and goal on that day, and a
    later recipe edit or weigh-in must not change what a kit already in the
    van contains.
    """

    __tablename__ = 'blend_orders'

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='blend_order_id'
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    blend_food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="RESTRICT"),
        nullable=False
    )

    # Set when the kit was bought in a cart with others and paid for in one
    # M-PESA payment (payment_history.basket_id). Null for a kit bought alone.
    basket_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
        index=True,
        comment="Kits paid for together in one cart payment share this id",
    )

    status: Mapped[BlendOrderStatus] = mapped_column(
        SqlEnum(BlendOrderStatus),
        nullable=False,
        default=BlendOrderStatus.AWAITING_PAYMENT,
    )

    # ── What is in the box ───────────────────────────────────────────────
    blend_name: Mapped[str] = mapped_column(String(50), nullable=False)
    slot: Mapped[str] = mapped_column(String(10), nullable=False, comment="pre | post")
    scale: Mapped[float] = mapped_column(Float, nullable=False)
    kcal: Mapped[float] = mapped_column(Float, nullable=False)
    macros: Mapped[dict] = mapped_column(JSON, nullable=False)
    packed_items: Mapped[list] = mapped_column(
        JSON, nullable=False, comment="Measured and sealed in the kit: [{name, food_id, grams, optional}]"
    )
    buy_fresh: Mapped[list] = mapped_column(
        JSON, nullable=False, comment="Perishables the customer adds: [{name, food_id, grams}]"
    )
    instructions: Mapped[list] = mapped_column(
        JSON, nullable=False, comment="Lines printed on the instruction card"
    )
    warnings: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    container_ml: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500",
        comment="Which branded container goes in the box: 500 or 1000"
    )

    # ── Money ────────────────────────────────────────────────────────────
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="KES")

    # ── Delivery ─────────────────────────────────────────────────────────
    delivery_address: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # In full, unlike the masked M-PESA number: the rider has to call it.
    contact_phone: Mapped[str] = mapped_column(String(15), nullable=False)

    # Set when payment confirms; the cut-off is judged then, not at checkout.
    # UTC, like every other timestamp in the schema.
    delivery_window_start: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivery_window_end: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Why the window is later than the cut-off alone would give: the Sunday or
    # holiday that was skipped. Null when the kit arrives on time.
    delivery_delay_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cancellation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False
    )

    blend = relationship("FoodModel")
