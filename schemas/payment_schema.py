import uuid
from typing import Optional, Dict, Union, List
from datetime import datetime
from pydantic import AliasChoices, BaseModel, Field
from utils.enums import PaymentMethod, PaymentStatus


class PaymentRead(BaseModel):
    # The model's attributes are `id` and `payment_metadata`; the wire names
    # are older than that and the app reads them.
    payment_id: uuid.UUID = Field(validation_alias=AliasChoices("payment_id", "id"))
    subscription_id: Optional[uuid.UUID] = None
    user_id: uuid.UUID
    # One or the other: what the payment bought.
    membership_id: Optional[uuid.UUID] = None
    blend_order_id: Optional[uuid.UUID] = None
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    amount: float
    currency: str
    # The M-PESA receipt once paid. The provider's request id is never exposed.
    payment_reference: Optional[str] = None
    payment_date: Optional[datetime] = None
    failure_reason: Optional[str] = None
    metadata: Optional[Dict] = Field(
        default_factory=dict,
        # payment_metadata first: on an ORM model `.metadata` is the table MetaData.
        validation_alias=AliasChoices("payment_metadata", "metadata"),
    )
    created_at: datetime

    class Config:
        from_attributes = True


class PaymentGet(BaseModel):
    payment_id: uuid.UUID


class CheckoutRequest(BaseModel):
    """Pay for a tier. Free users and paying users use the same call."""
    membership_id: uuid.UUID
    phone_number: str


class PaymentAttemptRead(BaseModel):
    """What the app polls while the customer is entering their PIN."""
    payment_id: str
    payment_status: PaymentStatus
    amount: float
    currency: str
    membership_id: Optional[str] = None
    membership_name: str
    tier: str
    receipt: Optional[str] = None
    failure_reason: Optional[str] = None
    # Filled in once paid, so the app can say "Elite until 3 November".
    subscription_end_date: Optional[datetime] = None
    created_at: datetime
    payment_date: Optional[datetime] = None


class PaymentAttemptResponse(BaseModel):
    status: str
    message: str
    payload: Union[PaymentAttemptRead, str]


class RetrievePaymentResponse(BaseModel):
    status: str
    message: str
    payload: Union[PaymentRead, List[PaymentRead], str]
