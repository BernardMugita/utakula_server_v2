"""Requests and replies for the website shop (routes/shop_routes.py)."""

from typing import List, Optional

from pydantic import BaseModel, Field

from utils.enums import BlendSlot, SessionDuration


class ShopBlend(BaseModel):
    id: str
    name: str
    swahili_name: Optional[str]
    description: Optional[str]
    image_url: Optional[str]
    kit_price: float
    # The standard dose; a customer's kit is sized to them at checkout.
    kcal: Optional[int]
    protein_g: Optional[float]
    carbs_g: Optional[float]
    fat_g: Optional[float]
    in_the_kit: List[str]
    add_fresh: List[str]
    allergens: List[str]
    suitable_for_conditions: List[str]


class ShopMe(BaseModel):
    username: str
    email: str
    has_athlete_profile: bool
    can_order: bool


class CartItem(BaseModel):
    blend_food_id: str
    # Before or after training: the dose differs.
    slot: BlendSlot
    quantity: int = Field(ge=1, le=10)


class QuoteRequest(BaseModel):
    items: List[CartItem] = Field(min_length=1, max_length=20)
    session_duration: Optional[SessionDuration] = None


class CheckoutRequest(QuoteRequest):
    # The M-PESA number the PIN prompt goes to.
    phone_number: str = Field(min_length=9, max_length=20)
    delivery_address: str = Field(min_length=5, max_length=500)
    delivery_notes: Optional[str] = Field(default=None, max_length=500)
    # Who the rider calls; defaults to the M-PESA number.
    contact_phone: Optional[str] = Field(default=None, max_length=20)


class QuoteLine(BaseModel):
    blend_food_id: str
    blend_name: str
    image_url: Optional[str]
    slot: str
    quantity: int
    unit_price: float
    line_total: float
    # Per kit, sized to this customer.
    kcal: int
    scale: float
    in_the_kit: List[str]
    add_fresh: List[str]
    warnings: List[str]


class QuoteResponse(BaseModel):
    lines: List[QuoteLine]
    kits: int
    total: float
    currency: str
    delivery_estimate: str
    delivery_delayed: bool
    delivery_delay_note: Optional[str]


class BasketRead(BaseModel):
    basket_id: str
    payment_id: str
    payment_status: str  # pending | completed | failed
    receipt: Optional[str]
    failure_reason: Optional[str]
    total: float
    currency: str
    kits: int
    delivery_label: Optional[str]
    orders: List[dict]
    message: Optional[str] = None
