from datetime import date, datetime
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field

from utils.enums import BlendOrderStatus, BlendSlot, PaymentStatus, SessionDuration


# --- Requests ---
class BlendOrderQuoteRequest(BaseModel):
    """Which blend, and for which session. The dose comes from the athlete
    profile, exactly as a prescription would. The client never sends grams."""

    blend_food_id: str
    slot: BlendSlot
    session_duration: Optional[SessionDuration] = None


class BlendOrderCheckoutRequest(BlendOrderQuoteRequest):
    # The M-PESA number the PIN prompt goes to.
    phone_number: str
    delivery_address: str = Field(min_length=5, max_length=500)
    delivery_notes: Optional[str] = Field(default=None, max_length=500)
    # Who the rider calls. Defaults to the M-PESA number.
    contact_phone: Optional[str] = None


class BlendOrderGet(BaseModel):
    order_id: str


class AdminBlendOrderStatusRequest(BaseModel):
    order_id: str
    status: BlendOrderStatus
    reason: Optional[str] = Field(default=None, max_length=500)


class AdminSetKitPriceRequest(BaseModel):
    blend_food_id: str
    # Whole KES, as M-PESA charges. Null takes the blend off sale.
    kit_price: Optional[int] = Field(default=None, ge=1)


# --- Payloads ---
class KitItem(BaseModel):
    name: str
    food_id: str
    grams: float
    optional: bool = False
    sealed_separately: bool = False


class BlendOrderQuote(BaseModel):
    blend_food_id: str
    blend_name: str
    slot: str
    scale: float
    total_kcal: float
    macros: Dict[str, Any]
    packed_items: List[KitItem]
    buy_fresh: List[KitItem]
    instructions: List[str]
    warnings: List[str] = []
    shake_ml: int
    container_ml: int
    amount: float
    currency: str = "KES"
    # If paid now. Fixed only once payment confirms.
    delivery_estimate: str
    # True when a Sunday or holiday pushes the kit back; the note says which.
    delivery_delayed: bool = False
    delivery_delay_note: Optional[str] = None


class BlendOrderPayment(BaseModel):
    payment_id: str
    payment_status: PaymentStatus
    receipt: Optional[str] = None
    failure_reason: Optional[str] = None


class BlendOrderRead(BaseModel):
    order_id: str
    status: BlendOrderStatus
    blend_food_id: str
    blend_name: str
    slot: str
    scale: float
    total_kcal: float
    macros: Dict[str, Any]
    packed_items: List[KitItem]
    buy_fresh: List[KitItem]
    instructions: List[str]
    warnings: List[str] = []
    container_ml: int
    amount: float
    currency: str
    delivery_address: str
    delivery_notes: Optional[str] = None
    contact_phone: str
    # Nairobi local time, with offset. Null until paid.
    delivery_window_start: Optional[datetime] = None
    delivery_window_end: Optional[datetime] = None
    delivery_label: Optional[str] = None
    delivery_delay_reason: Optional[str] = None
    paid_at: Optional[datetime] = None
    dispatched_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    cancellation_reason: Optional[str] = None
    created_at: datetime
    payment: Optional[BlendOrderPayment] = None


class BlendOrderQuoteResponse(BaseModel):
    status: str
    message: str
    payload: Optional[BlendOrderQuote] = None


class BlendOrderResponse(BaseModel):
    status: str
    message: str
    payload: Union[BlendOrderRead, str, None] = None


class BlendOrderListResponse(BaseModel):
    status: str
    message: str
    payload: List[BlendOrderRead] = []


class AdminHolidayRequest(BaseModel):
    holiday_date: date
    name: str = Field(min_length=2, max_length=60)


class AdminRemoveHolidayRequest(BaseModel):
    holiday_date: date
