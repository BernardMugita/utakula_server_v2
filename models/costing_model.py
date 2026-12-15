"""What Utakula pays for what it sells: ingredients, per-kit costs, the target margin.

Prices paid change, and an order should be costed at what its ingredients cost
when it was paid for, so an ingredient's cost is a history: a new price is a new
row with its own ``effective_from``, never an edit. The cost in force at any
moment is the latest row that had taken effect by then.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Numeric, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class CostBasis:
    PER_KIT = "per_kit"                    # a fixed KES amount on every kit
    PERCENT_OF_PRICE = "percent_of_price"  # a share of what the customer paid


class IngredientCostModel(Base):
    __tablename__ = "ingredient_costs"
    __table_args__ = (
        Index("idx_ingredient_costs_food_from", "food_id", "effective_from"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4()), name="ingredient_cost_id"
    )
    # Cascades: the cost of a food that no longer exists means nothing.
    food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="CASCADE"), nullable=False
    )
    cost_per_kg: Mapped[float] = mapped_column(
        Numeric(10, 2), nullable=False, comment="KES paid per kilogram (or litre) as bought"
    )
    effective_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    supplier: Mapped[str] = mapped_column(String(80), nullable=True)
    note: Mapped[str] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class CostItemModel(Base):
    """A cost on every kit beyond its ingredients: container, sachets, delivery, fees."""

    __tablename__ = "cost_items"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4()), name="cost_item_id"
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    amount: Mapped[float] = mapped_column(
        Numeric(10, 2), nullable=False, comment="KES per kit, or a percentage when basis is percent_of_price"
    )
    basis: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="per_kit | percent_of_price"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class CostingSettingModel(Base):
    """Named costing settings, one row each: target_margin_percent."""

    __tablename__ = "costing_settings"

    key: Mapped[str] = mapped_column(String(40), primary_key=True, name="setting_key")
    value: Mapped[str] = mapped_column(String(255), nullable=False)
