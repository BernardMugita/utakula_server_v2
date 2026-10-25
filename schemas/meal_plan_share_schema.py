from enum import Enum
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from schemas.meal_plan_schema import DayMealPlan
from utils.enums import ShareRole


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


class ShareRef(BaseModel):
    """Names one share: an invite to answer, a member to manage."""

    share_id: str


class ShareRoleRequest(BaseModel):
    share_id: str
    role: ShareRole


class ShareMember(BaseModel):
    share_id: str
    user_id: str
    username: str
    email: str
    status: str
    role: str
    invited_at: datetime
    expires_at: Optional[datetime] = None


class PlanMembersPayload(BaseModel):
    meal_plan_id: str
    seats_used: int
    seats_total: int
    # Read-only for everyone but the owner's own edits: lapsed, or over the
    # tier's limit.
    paused: bool
    members: list[ShareMember]


class PlanMembersResponse(BaseModel):
    status: str
    message: str
    payload: PlanMembersPayload | str


class ShareChangeResponse(BaseModel):
    status: str
    message: str
    payload: ShareMember | str


class SharedPlan(BaseModel):
    """A plan someone else owns, as one of its members sees it."""

    share_id: str
    meal_plan_id: str
    owner_id: str
    owner: str
    role: str
    can_edit: bool
    paused: bool
    meal_plan: list[DayMealPlan]


class SharedPlansResponse(BaseModel):
    status: str
    message: str
    payload: list[SharedPlan] | str


class InviteLink(BaseModel):
    code: str
    link: str
    created_at: datetime
    expires_at: datetime


class InviteLinkResponse(BaseModel):
    status: str
    message: str
    payload: InviteLink | str


class InviteLinksResponse(BaseModel):
    status: str
    message: str
    payload: list[InviteLink] | str


class InviteCodeRequest(BaseModel):
    """A code as typed or scanned, or the whole link."""

    code: str = Field(..., min_length=4, max_length=200)


class JoinedPlan(BaseModel):
    share_id: str
    meal_plan_id: str
    owner: str
    plan_type: str


class JoinResponse(BaseModel):
    status: str
    message: str
    payload: JoinedPlan | str
