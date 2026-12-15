from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class PantryItemUpsert(BaseModel):
    """One line of stock the user is adding or correcting."""

    food_id: str
    quantity_grams: float = Field(..., gt=0, description="Stock on hand, in grams")
    unit: str = Field(default="g", description="Display unit the user thinks in")
    purchased_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


class PantryAddRequest(BaseModel):
    """Bulk upsert. Adding what you bought is one action, not one per item."""

    items: list[PantryItemUpsert]
    # Buying more rice should top up rather than overwrite; correcting a wrong
    # entry should replace. The client knows which it is, so it says.
    replace: bool = Field(
        default=False,
        description="True replaces the stored quantity; False adds to it.",
    )


class PantryItemRemove(BaseModel):
    food_id: str


class PantryItemRead(BaseModel):
    id: str
    food_id: str
    food_name: str
    image_url: Optional[str] = None
    role: Optional[str] = None
    # False for a base ingredient. The pantry holds both now — a dish cooked
    # ahead, and the flour the next batch will be made from — and only one of
    # them is something a meal plan can serve.
    is_plannable: bool = True
    quantity_grams: float
    unit: str
    purchased_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    days_until_expiry: Optional[float] = None

    class Config:
        from_attributes = True


class PantryResponse(BaseModel):
    status: str
    message: str
    payload: list[PantryItemRead] | str
    # Whose stock this is, when it is not the caller's: the owner of the
    # shared plan they cook from. None for their own pantry.
    shared_from: Optional[str] = None


class PantrySeedRequest(BaseModel):
    """Fill an empty pantry from what the user has actually been eating."""

    default_quantity_grams: float = Field(
        default=1000.0,
        gt=0,
        description="Starting stock assumed for each food, for the user to correct.",
    )
    limit: int = Field(default=25, gt=0, le=100)
