"""Sharing a meal plan: inviting people to it.

Only the owner can invite, and only to their own plan: the plan is looked up
from the caller, never taken from the request. That is the hole the previous
``/invite/send_out_invites`` had — it took a ``meal_plan_id`` and added members
to whatever plan it named.

An invite is pending until the invitee answers it from their alerts. It holds
one of the owner's seats while it waits, and lapses after ``INVITE_TTL``.
"""

import logging
from datetime import datetime

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from controllers.helpers import alerts
from controllers.helpers.billing import load_subscription
from controllers.helpers.feature_access import (
    ELITE_MAX_SHARED_USERS,
    is_admin,
    max_shared_users,
)
from controllers.helpers.meal_plan_shares import (
    INVITE_TTL,
    effective_status,
    normalise_email,
    seats_taken,
)
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.user_model import UserModel
from schemas.meal_plan_share_schema import (
    InviteOutcome,
    InviteResult,
    ShareInvitePayload,
    ShareInviteRequest,
    ShareInviteResponse,
)
from utils.enums import AlertType, ShareRole, ShareStatus
from utils.rate_limit import SlidingWindowLimiter

logger = logging.getLogger(__name__)

# Per owner, not per address: an invite is a lookup of whether an email has an
# account, and this bounds how fast anyone can ask.
invite_attempts = SlidingWindowLimiter(max_requests=20, window_seconds=3600)


class MealPlanShareController:
    def invite(self, db: Session, request: ShareInviteRequest, current_user: dict):
        owner_id = current_user["user_id"]

        retry_after = invite_attempts.check(owner_id)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many invites. Please try again later.",
                headers={"Retry-After": str(max(1, int(retry_after) + 1))},
            )

        plan = db.query(MealPlanModel).filter(MealPlanModel.user_id == owner_id).first()
        if plan is None:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content=ShareInviteResponse(
                    status="error",
                    message="Save a meal plan before inviting anyone to it.",
                    payload="",
                ).model_dump(),
            )

        try:
            owner = db.get(UserModel, owner_id)
            if is_admin(current_user.get("role")):
                limit = ELITE_MAX_SHARED_USERS
            else:
                limit = max_shared_users(load_subscription(db, owner_id))

            shares = {
                share.user_id: share
                for share in db.query(MealPlanShareModel)
                .filter(MealPlanShareModel.meal_plan_id == plan.id)
                .all()
            }
            now = datetime.utcnow()
            results: list[InviteResult] = []
            invited: list[MealPlanShareModel] = []

            for email in dict.fromkeys(normalise_email(e) for e in request.emails):
                user = db.query(UserModel).filter(func.lower(UserModel.email) == email).first()

                if user is None:
                    results.append(InviteResult(email=email, outcome=InviteOutcome.NOT_FOUND))
                    continue
                if user.id == owner_id:
                    results.append(InviteResult(email=email, outcome=InviteOutcome.SELF))
                    continue

                share = shares.get(user.id)
                current = effective_status(share, now) if share else None
                if current == ShareStatus.ACCEPTED.value:
                    results.append(InviteResult(email=email, outcome=InviteOutcome.ALREADY_MEMBER, share_id=share.id))
                    continue
                if current == ShareStatus.PENDING.value:
                    results.append(InviteResult(email=email, outcome=InviteOutcome.ALREADY_INVITED, share_id=share.id))
                    continue
                if seats_taken(shares.values(), now) >= limit:
                    results.append(InviteResult(email=email, outcome=InviteOutcome.LIMIT_REACHED))
                    continue

                if share is None:
                    share = MealPlanShareModel(
                        meal_plan_id=plan.id, user_id=user.id, invited_by=owner_id,
                        role=ShareRole.VIEWER.value,
                    )
                    db.add(share)
                    shares[user.id] = share
                # Declined, left, removed or lapsed: the same row, asked again.
                share.status = ShareStatus.PENDING.value
                share.invited_by = owner_id
                share.created_at = now
                share.responded_at = None
                share.expires_at = now + INVITE_TTL
                db.flush()

                invited.append(share)
                results.append(InviteResult(email=email, outcome=InviteOutcome.INVITED, share_id=share.id))

            db.commit()

            for share in invited:
                alerts.notify(
                    db, share.user_id, AlertType.PLAN_INVITE,
                    title=f"{owner.username} wants to share their meal plan",
                    body="Accept to see their week alongside yours. Your own plan stays as it is.",
                    data={"share_id": share.id, "meal_plan_id": plan.id, "owner": owner.username},
                )

            return ShareInviteResponse(
                status="success",
                message=f"{len(invited)} invited",
                payload=ShareInvitePayload(
                    meal_plan_id=plan.id,
                    seats_used=seats_taken(shares.values(), now),
                    seats_total=limit,
                    results=results,
                ),
            )
        except Exception:
            db.rollback()
            logger.exception("Error sending meal plan invites")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=ShareInviteResponse(
                    status="error", message="Could not send your invites", payload=""
                ).model_dump(),
            )
