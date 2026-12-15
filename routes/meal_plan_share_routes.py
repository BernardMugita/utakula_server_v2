from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.helpers.feature_access import Feature
from controllers.meal_plan_share_controller import MealPlanShareController
from schemas.meal_plan_share_schema import (
    InviteCodeRequest,
    InviteLinkResponse,
    InviteLinksResponse,
    JoinResponse,
    PlanMembersResponse,
    ShareChangeResponse,
    ShareInviteRequest,
    ShareInviteResponse,
    ShareRef,
    ShareRoleRequest,
    SharedPlansResponse,
)
from utils.auth_dependency import get_current_user, require_feature

router = APIRouter(prefix="/meal_plans/shares", tags=["Meal plan sharing"])
share_controller = MealPlanShareController()

# Sharing is the owner's paid feature. Members are never gated: answering an
# invite and reading a shared plan stay free. A lapsed owner keeps the reads —
# seeing who is on the plan, and removing them — so they can get back within
# their limit; inviting and handing out editing need a live subscription.
_owner_read = require_feature(Feature.SHARED_MEAL_PLAN, write=False)
_owner_write = require_feature(Feature.SHARED_MEAL_PLAN)


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Owner ────────────────────────────────────────────────────────────────────

@router.post("/invite", response_model=ShareInviteResponse)
async def invite(
    request: ShareInviteRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_write),
):
    """Invite people by email to the caller's own meal plan."""
    return share_controller.invite(db, request, current_user)


@router.post("/members", response_model=PlanMembersResponse)
async def list_members(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_read),
):
    """Who is on the caller's plan, or invited to it, and how many seats are left."""
    return share_controller.list_members(db, current_user)


@router.post("/remove", response_model=ShareChangeResponse)
async def remove_member(
    request: ShareRef = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_read),
):
    """Remove a member, or withdraw an unanswered invite."""
    return share_controller.remove_member(db, request, current_user)


@router.post("/set_role", response_model=ShareChangeResponse)
async def set_role(
    request: ShareRoleRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_write),
):
    """Let a member edit the plan, or take that back."""
    return share_controller.set_role(db, request, current_user)


# ── Member ───────────────────────────────────────────────────────────────────

@router.post("/accept", response_model=ShareChangeResponse)
async def accept(
    request: ShareRef = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    return share_controller.accept(db, request, current_user)


@router.post("/decline", response_model=ShareChangeResponse)
async def decline(
    request: ShareRef = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    return share_controller.decline(db, request, current_user)


@router.post("/leave", response_model=ShareChangeResponse)
async def leave(
    request: ShareRef = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    return share_controller.leave(db, request, current_user)


@router.post("/shared_with_me", response_model=SharedPlansResponse)
async def shared_with_me(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Every plan the caller has accepted an invite to, hydrated."""
    return share_controller.shared_with_me(db, current_user)


# ── Invite links ─────────────────────────────────────────────────────────────

@router.post("/links/create", response_model=InviteLinkResponse)
async def create_link(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_write),
):
    """A one-use invite code for the caller's plan, to send as a link or QR code."""
    return share_controller.create_link(db, current_user)


@router.post("/links/list", response_model=InviteLinksResponse)
async def list_links(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_read),
):
    """The caller's invite links nobody has used yet."""
    return share_controller.list_links(db, current_user)


@router.post("/links/revoke", response_model=InviteLinkResponse)
async def revoke_link(
    request: InviteCodeRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(_owner_read),
):
    """Cancel an invite link. Open to a lapsed owner: it only takes access away."""
    return share_controller.revoke_link(db, request, current_user)


@router.post("/join", response_model=JoinResponse)
async def join(
    request: InviteCodeRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """Join a plan with an invite code or link. Free: it is the owner who pays."""
    return share_controller.join(db, request, current_user)
