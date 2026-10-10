from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class InviteOutcome(str, Enum):
    INVITED = "invited"
    ALREADY_INVITED = "already_invited"
    ALREADY_MEMBER = "already_member"
    NOT_FOUND = "not_found"            # no Utakula account with that email
    SELF = "self"
    LIMIT_REACHED = "limit_reached"


class ShareInviteRequest(BaseModel):
    """Invite people, by email, to the caller's own meal plan."""

    emails: list[str] = Field(..., min_length=1, max_length=10)

    @field_validator("emails")
    @classmethod
    def looks_like_emails(cls, emails: list[str]) -> list[str]:
        for email in emails:
            if "@" not in (email or "") or len(email) > 100:
                raise ValueError(f"'{email}' is not an email address")
        return emails


class InviteResult(BaseModel):
    email: str
    outcome: InviteOutcome
    share_id: Optional[str] = None


class ShareInvitePayload(BaseModel):
    meal_plan_id: str
    seats_used: int
    seats_total: int
    results: list[InviteResult]


class ShareInviteResponse(BaseModel):
    status: str
    message: str
    payload: ShareInvitePayload | str
