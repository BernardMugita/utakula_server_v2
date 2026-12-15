from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class AlertRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    alert_type: str
    title: str
    body: str
    data: dict = {}
    read_at: Optional[datetime] = None
    acted_at: Optional[datetime] = None
    created_at: datetime


class AlertListRequest(BaseModel):
    unread_only: bool = False
    limit: int = Field(default=50, gt=0, le=100)
    # Created-at of the oldest alert already shown, for the next page.
    before: Optional[datetime] = None


class AlertMarkReadRequest(BaseModel):
    alert_ids: list[str] = Field(..., min_length=1, max_length=100)


class AlertListResponse(BaseModel):
    status: str
    message: str
    payload: list[AlertRead] | str


class UnreadCount(BaseModel):
    unread: int


class UnreadCountResponse(BaseModel):
    status: str
    message: str
    payload: UnreadCount | str
