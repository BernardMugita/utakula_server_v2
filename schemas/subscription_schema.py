import uuid
from typing import Dict, Optional, Union, List
from datetime import datetime
from pydantic import AliasChoices, BaseModel, Field
from utils.enums import SubscriptionStatus, PaymentMethod


class StartTrialRequest(BaseModel):
    """Try a tier for free. One trial per user, ever."""
    membership_id: uuid.UUID


class SubscriptionCancel(BaseModel):
    cancellation_reason: Optional[str] = None


class SubscriptionRead(BaseModel):
    # The model attribute is `id`; the column, and the wire, say subscription_id.
    subscription_id: uuid.UUID = Field(validation_alias=AliasChoices("subscription_id", "id"))
    user_id: uuid.UUID
    membership_id: uuid.UUID
    subscription_status: SubscriptionStatus
    payment_method: Optional[PaymentMethod] = None
    payment_reference: Optional[str] = None
    amount_paid: Optional[float] = None
    currency: str
    subscription_start_date: datetime
    subscription_end_date: datetime
    next_billing_date: Optional[datetime] = None
    auto_renew: bool
    cancelled_at: Optional[datetime] = None
    cancellation_reason: Optional[str] = None
    trial_used: bool
    trial_start_date: Optional[datetime] = None
    trial_end_date: Optional[datetime] = None
    grace_period_start_date: Optional[datetime] = None
    grace_period_end_date: Optional[datetime] = None
    grace_periods_used: int
    days_remaining: Optional[int] = None  # Computed field
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SubscriptionStatusResponse(BaseModel):
    """Everything the app needs to draw the plan card and the locks.

    A user with no subscription is on the free tier: `tier` is "free",
    `has_active_subscription` is false and every paid feature is "none".
    """
    has_active_subscription: bool
    subscription_status: Optional[SubscriptionStatus] = None
    days_remaining: Optional[int] = None
    features_available: bool
    message: str
    # free | plus | elite. Monthly and annual variants collapse into their tier.
    tier: str = "free"
    membership_id: Optional[str] = None
    membership_name: Optional[str] = None
    subscription_end_date: Optional[datetime] = None
    auto_renew: bool = False
    # Whether start_trial would succeed — never used one, nothing live now.
    trial_available: bool = True
    show_payment_prompt: bool = False
    # Admins reach every paid feature whatever their plan; `features` is all
    # "full" for them and `tier` still reports what they actually pay for.
    is_admin: bool = False
    # Per paid feature: "full", "read_only" or "none". Keys are the
    # feature_access.Feature values — pantry, shopping_list, athlete_zero,
    # preparation_instructions.
    features: Dict[str, str] = {}


class CreateSubscriptionResponse(BaseModel):
    status: str
    message: str
    payload: Union[SubscriptionRead, str]


class RetrieveSubscriptionResponse(BaseModel):
    status: str
    message: str
    payload: Union[SubscriptionRead, List[SubscriptionRead], str]


class CancelSubscriptionResponse(BaseModel):
    status: str
    message: str
    payload: Union[SubscriptionRead, str]
