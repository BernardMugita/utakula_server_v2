from decimal import Decimal
from typing import List, Optional, Union
import uuid
from enum import Enum
from sqlalchemy import JSON, Boolean, String, Integer, Numeric, Enum as SqlEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship
from models.models import Base
from utils.enums import FoodAllergy, DietaryRestriction, MedicalDietaryCondition

class MealTypeEnum(str, Enum):
    BREAKFAST = "breakfast or snack"
    SUPPER_OR_LUNCH = "lunch or supper"
    FRUIT = "fruit"
    BEVERAGE = "beverage"
    SIDE_DISH = "side dish"
    

class FoodModel(Base):
    __tablename__ = 'foods'
    
    id: Mapped[str] = mapped_column(
        String(36), 
        primary_key=True,
        default=lambda: str(uuid.uuid4()), 
        unique=True,
        name='food_id'
    )
    image_url: Mapped[str] = mapped_column(String(100), nullable=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    macro_nutrient: Mapped[str] = mapped_column(String(50), nullable=False)

    # What this food is called locally, and what it is for. Both nullable: the
    # library has neither today. Blends are the first foods whose names carry
    # no meaning on sight — "Nguvu" tells an athlete nothing without them.
    swahili_name: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    
    # Enum type for meal_type
    meal_type: Mapped[MealTypeEnum] = mapped_column(SqlEnum(MealTypeEnum), nullable=False)
    
    # NEW: Reference portion size (all calories are per this amount)
    reference_portion_grams: Mapped[int] = mapped_column(
        Integer,
        default=100,
        # Matches the database, which already defaults this to 100. Declaring it
        # keeps a bulk insert that bypasses the ORM from failing on a NOT NULL
        # column, and stops autogenerate proposing to strip the default.
        server_default="100",
        nullable=False,
        comment="Reference portion size in grams (default 100g). All calorie data is per this amount."
    )

    # What part of a plate this food plays. Nullable on purpose: where it is
    # absent the role is derived from meal_type and macro_nutrient, so an
    # unbackfilled food still competes for a slot. The column is needed because
    # macro_nutrient cannot identify a vegetable — nothing in the library is
    # tagged Fiber, so leafy greens currently derive as staples.
    role: Mapped[Optional[str]] = mapped_column(
        String(20),
        nullable=True,
        comment="staple | protein | vegetable | fruit | beverage | side"
    )

    # Whether this food may be served as a meal. Base ingredients — flour, oil,
    # tea leaves — are shoppable and can sit in a pantry, but nobody should be
    # offered 300 g of wheat flour as a staple. Defaults true so every food that
    # exists today keeps competing for a slot exactly as it does now.
    is_plannable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="1",
        default=True,
        comment="False for base ingredients: shoppable and storable, never planned"
    )

    # Whether this food survives in a sealed sachet until the customer opens it.
    # A blend kit packs everything that does and lists the rest — milk,
    # bananas — for the customer to buy fresh.
    is_perishable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="0",
        default=False,
        comment="True for fresh goods a blend kit cannot ship: the customer buys them"
    )

    # Packed in its own sachet inside the kit rather than with the rest of the
    # dose: fresh ginger, whose smell and moisture would get into the oats.
    sealed_separately: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="0",
        default=False,
        comment="Shipped in a kit, but in its own sachet"
    )

    # What one blend kit costs, in whole KES. Only blends carry it; a blend
    # without one is listed but cannot be ordered.
    kit_price: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(10, 2),
        nullable=True,
        comment="KES price of one delivered kit; null means not on sale"
    )

    # ARRAY columns for lists of enums - store as strings
    allergens: Mapped[Optional[List[str]]] = mapped_column(
        JSON, 
        nullable=True, 
        default=[]
    )
    dietary_tags: Mapped[Optional[List[str]]] = mapped_column(
        JSON,
        nullable=True, 
        default=[]
    )
    suitable_for_conditions: Mapped[Optional[List[str]]] = mapped_column(
        JSON,
        nullable=True, 
        default=[]
    )
    
    # Relationship with CalorieModel
    calories = relationship("CalorieModel", back_populates="food", uselist=False)

    # What this food is made of. Empty for a base food, which is what makes it
    # base — the expansion recurses until it runs out of edges.
    ingredients = relationship(
        "FoodIngredientModel",
        foreign_keys="FoodIngredientModel.food_id",
        back_populates="food",
        cascade="all, delete-orphan",
    )