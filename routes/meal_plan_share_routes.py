from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.helpers.feature_access import Feature
from controllers.meal_plan_share_controller import MealPlanShareController
from controllers.new_meal_plan_controller import MealPlanController
from schemas.meal_plan_share_schema import (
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
meal_plan_controller = MealPlanController()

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
    return share_controller.shared_with_me(db, current_user, meal_plan_controller._hydrate_meal_plan)
