import uuid

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base


class FoodIngredientModel(Base):
    """What a food is made of, when it is made of other foods.

    A self-referential edge on `foods`, because an ingredient is not a
    different kind of thing from a food — it is simply a food nothing else is
    derived from. That keeps one catalogue, one pantry and one set of
    nutrition, and it is what lets a shopping list be defined at all: expand
    the derived foods, keep the rest.

    Edges may point at intermediate foods rather than raw goods. Pilau names
    Rice (Cooked), which itself names dry rice, so a yield ratio is authored
    once and every dish containing rice inherits it. Correcting that ratio
    corrects all of them.
    """

    __tablename__ = 'food_ingredients'

    __table_args__ = (
        # One edge per pair. Needing two lots of the same ingredient is one
        # larger quantity, not a second row for the expansion to sum.
        UniqueConstraint("food_id", "ingredient_id", name="uq_food_ingredient"),
        # Expansion recurses, so a food made of itself is a hung request rather
        # than a wrong number. This catches the one-step case in the database;
        # longer loops are refused in the controller, which can see the graph.
        CheckConstraint("food_id <> ingredient_id", name="ck_food_ingredient_not_self"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='food_ingredient_id'
    )

    # RESTRICT on both sides. Unlike a pantry, which is current state, these
    # edges are the definition of a food: silently dropping one would leave a
    # dish quietly shopping as itself, which looks like working software.
    food_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="RESTRICT"),
        nullable=False,
        comment="The derived food — the dish"
    )

    ingredient_id: Mapped[str] = mapped_column(
        ForeignKey("foods.food_id", ondelete="RESTRICT"),
        nullable=False,
        comment="Another row in foods, itself derived or not"
    )

    # Measured against the parent's reference_portion_grams, not against 100 g,
    # so it travels with the portion maths already in the generator. A G-gram
    # serving of the parent uses (G / parent.reference_portion_grams) of this.
    grams_per_reference: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        comment="Grams of this ingredient per one reference portion of the parent food"
    )

    # Salt, oil, spices. Kept on the edge rather than on the ingredient because
    # it is a property of the pairing: oil is incidental to mandazi and the
    # entire point of a bottle of cooking oil.
    optional: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="0",
        default=False,
        comment="Assumed already in the kitchen; listed separately, not counted as shopping"
    )

    food = relationship("FoodModel", foreign_keys=[food_id], back_populates="ingredients")
    ingredient = relationship("FoodModel", foreign_keys=[ingredient_id])
