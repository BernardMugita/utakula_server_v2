"""Sharing a meal plan: inviting people, answering, leaving, managing.

Only the owner can invite, and only to their own plan: the plan is looked up
from the caller, never taken from the request. That is the hole the previous
``/invite/send_out_invites`` had — it took a ``meal_plan_id`` and added members
to whatever plan it named.

An invite is pending until the invitee answers it from their alerts. It holds
one of the owner's seats while it waits, and lapses after ``INVITE_TTL``.

Every share endpoint finds the share through the caller — a member's own
share, or a share on the caller's own plan — so an id belonging to anyone else
reads as not found. ``meal_plan.members`` is rewritten from the accepted
shares whenever they change, for app builds that still read it.
"""

import logging
from datetime import datetime
from typing import Optional

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from controllers.helpers import alerts
from controllers.helpers.billing import load_subscription
from controllers.helpers.plan_choice import forget_plan
from controllers.helpers.feature_access import (
    ELITE_MAX_SHARED_USERS,
    Access,
    Feature,
    access_to,
    is_admin,
    max_shared_users,
)
from controllers.helpers.meal_plan_shares import (
    INVITE_TTL,
    LINK_TTL,
    MAX_OPEN_LINKS,
    accepted_member_ids,
    effective_status,
    is_paused,
    link_for,
    new_link_code,
    normalise_code,
    normalise_email,
    seats_taken,
)
from models.meal_plan_invite_link_model import MealPlanInviteLinkModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.user_model import UserModel
from schemas.meal_plan_share_schema import (
    InviteCodeRequest,
    InviteLink,
    InviteLinkResponse,
    InviteLinksResponse,
    JoinedPlan,
    JoinResponse,
    InviteOutcome,
    InviteResult,
    PlanMembersPayload,
    PlanMembersResponse,
    ShareChangeResponse,
    ShareInvitePayload,
    ShareInviteRequest,
    ShareInviteResponse,
    ShareMember,
    ShareRef,
    ShareRoleRequest,
    SharedPlan,
    SharedPlansResponse,
)
from utils.enums import AlertType, ShareRole, ShareStatus
from utils.rate_limit import SlidingWindowLimiter

logger = logging.getLogger(__name__)


def owner_terms(db: Session, owner_id: str) -> tuple[bool, int]:
    """Whether the owner may share right now, and with how many people.

    Read from the owner's subscription, never the caller's: a member's tier has
    nothing to do with the plan they were invited to.
    """
    owner = db.get(UserModel, str(owner_id))
    if owner is not None and is_admin(owner.role):
        return True, ELITE_MAX_SHARED_USERS
    subscription = load_subscription(db, owner_id)
    can_share = access_to(subscription, Feature.SHARED_MEAL_PLAN) == Access.FULL
    return can_share, max_shared_users(subscription)


def plan_is_paused(db: Session, plan: MealPlanModel, shares=None) -> bool:
    if shares is None:
        shares = db.query(MealPlanShareModel).filter(
            MealPlanShareModel.meal_plan_id == plan.id
        ).all()
    can_share, limit = owner_terms(db, plan.user_id)
    return is_paused(can_share, seats_taken(shares), limit)


def _hydrated_week(db: Session, plan: MealPlanModel) -> list:
    # Imported here: the planner imports this module.
    from controllers.new_meal_plan_controller import MealPlanController

    return MealPlanController()._hydrate_meal_plan(db, plan)["meal_plan"]


def sync_sharing(db: Session, plan: MealPlanModel) -> Optional[str]:
    """Record a pause or a resume the moment either is noticed.

    Returns ``"paused"``, ``"resumed"`` or None. Commits when it changes
    anything, and tells the owner and every member.

    It is called wherever the answer matters: before an owner's save (so the
    snapshot is the version from before the pause, never after an edit made
    during it), when members read the plan, after the expiry job and a
    payment, and after a member is removed. Any one of those is enough to
    keep members on the right version; the others make the alert prompt.
    """
    paused = plan_is_paused(db, plan)
    if paused == (plan.sharing_paused_at is not None):
        return None

    members = [
        share.user_id
        for share in db.query(MealPlanShareModel).filter(
            MealPlanShareModel.meal_plan_id == plan.id,
            MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
        )
    ]
    if paused:
        plan.shared_snapshot = _hydrated_week(db, plan)
        plan.sharing_paused_at = datetime.utcnow()
    else:
        plan.shared_snapshot = None
        plan.sharing_paused_at = None
    db.commit()

    # Nobody to tell about a plan nobody shares.
    if not members:
        return "paused" if paused else "resumed"

    owner = db.get(UserModel, plan.user_id)
    can_share, limit = owner_terms(db, plan.user_id)
    if paused:
        why = (
            "your subscription no longer includes sharing"
            if not can_share
            else f"your plan allows {limit} {'person' if limit == 1 else 'people'} and more are on it"
        )
        alerts.notify(
            db, owner.id, AlertType.ACCESS_PAUSED,
            title="Sharing your meal plan is paused",
            body=(
                f"Because {why}, the people on your plan now see it as it was. "
                "You can keep changing it; they will see your changes once sharing is back."
            ),
            data={"meal_plan_id": plan.id, "role": "owner", "reason": "lapsed" if not can_share else "over_limit"},
        )
        for member_id in members:
            alerts.notify(
                db, member_id, AlertType.ACCESS_PAUSED,
                title=f"{owner.username}'s plan is paused",
                body="You still have it, as it was when sharing stopped. Changes will show again once it is back.",
                data={"meal_plan_id": plan.id, "role": "member"},
            )
    else:
        for member_id in members:
            alerts.notify(
                db, member_id, AlertType.ACCESS_RESUMED,
                title=f"{owner.username}'s plan is shared again",
                body="You are seeing their latest week.",
                data={"meal_plan_id": plan.id, "role": "member"},
            )
        alerts.notify(
            db, owner.id, AlertType.ACCESS_RESUMED,
            title="Your meal plan is shared again",
            body="The people on it see your latest week.",
            data={"meal_plan_id": plan.id, "role": "owner"},
            send_push=False,
        )
    return "paused" if paused else "resumed"


def sync_owner_sharing(db: Session, owner_id: str) -> Optional[str]:
    """``sync_sharing`` for the plan ``owner_id`` owns. Never raises.

    For the billing paths, where the subscription is already settled and a
    failure here must not undo or hide that.
    """
    try:
        plan = db.query(MealPlanModel).filter(MealPlanModel.user_id == str(owner_id)).first()
        return sync_sharing(db, plan) if plan else None
    except Exception:
        db.rollback()
        logger.warning("Could not sync sharing for %s", owner_id, exc_info=True)
        return None


def shared_week(db: Session, plan: MealPlanModel) -> list:
    """What a member is shown: the frozen week while paused, else the live one."""
    sync_sharing(db, plan)
    if plan.sharing_paused_at is not None and plan.shared_snapshot is not None:
        return plan.shared_snapshot
    return _hydrated_week(db, plan)


def sync_members(db: Session, plan: MealPlanModel) -> None:
    """Keep the legacy members column equal to the accepted shares."""
    shares = db.query(MealPlanShareModel).filter(
        MealPlanShareModel.meal_plan_id == plan.id
    ).all()
    plan.members = accepted_member_ids(shares)


def editable_plan_for(db: Session, user_id: str, meal_plan_id: str):
    """The shared plan ``user_id`` may change, or why not.

    Returns ``(plan, None)`` or ``(None, (status_code, message))``. Only an
    accepted editor of an unpaused plan gets the plan.
    """
    row = (
        db.query(MealPlanShareModel, MealPlanModel)
        .join(MealPlanModel, MealPlanModel.id == MealPlanShareModel.meal_plan_id)
        .filter(
            MealPlanShareModel.meal_plan_id == meal_plan_id,
            MealPlanShareModel.user_id == user_id,
            MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
        )
        .first()
    )
    if row is None:
        return None, (status.HTTP_404_NOT_FOUND, "That meal plan was not found.")
    share, plan = row
    if share.role != ShareRole.EDITOR.value:
        return None, (
            status.HTTP_403_FORBIDDEN,
            "You can see this plan but not change it. Ask its owner to let you edit.",
        )
    if plan_is_paused(db, plan):
        return None, (
            status.HTTP_409_CONFLICT,
            "Sharing on this plan is paused, so it is read-only for now.",
        )
    return plan, None


def announce_plan_update(db: Session, plan: MealPlanModel, actor_id: str) -> int:
    """Tell everyone else on the plan that it changed. Returns how many were told.

    A plan saved five times in an evening is one piece of news: someone who
    has not yet read the last update is not told again. Nobody is told while
    sharing is paused: the change does not reach them.
    """
    if plan.sharing_paused_at is not None:
        return 0
    owner = db.get(UserModel, plan.user_id)
    actor = db.get(UserModel, str(actor_id))
    members = [
        share.user_id
        for share in db.query(MealPlanShareModel).filter(
            MealPlanShareModel.meal_plan_id == plan.id,
            MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
        )
    ]
    recipients = [uid for uid in [plan.user_id, *members] if str(uid) != str(actor_id)]

    told = 0
    for user_id in dict.fromkeys(str(uid) for uid in recipients):
        unread = any(
            alert.read_at is None and alert.data.get("meal_plan_id") == plan.id
            for alert in alerts.open_alerts(db, user_id, AlertType.PLAN_UPDATED)
        )
        if unread:
            continue
        if str(actor_id) == str(plan.user_id):
            title = f"{owner.username} updated their meal plan"
        elif user_id == str(plan.user_id):
            title = f"{actor.username} changed your meal plan"
        else:
            title = f"{actor.username} changed {owner.username}'s meal plan"
        alerts.notify(
            db, user_id, AlertType.PLAN_UPDATED,
            title=title,
            body="Open it to see this week's meals.",
            data={"meal_plan_id": plan.id},
        )
        told += 1
    return told


def _member_view(share: MealPlanShareModel, user: UserModel) -> ShareMember:
    return ShareMember(
        share_id=share.id,
        user_id=str(share.user_id),
        username=user.username,
        email=user.email,
        status=effective_status(share),
        role=share.role,
        invited_at=share.created_at,
        expires_at=share.expires_at if share.status == ShareStatus.PENDING.value else None,
    )


def _not_found(response_type, message="That share was not found."):
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=response_type(status="error", message=message, payload="").model_dump(),
    )


def _conflict(response_type, message):
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=response_type(status="error", message=message, payload="").model_dump(),
    )

# Per owner, not per address: an invite is a lookup of whether an email has an
# account, and this bounds how fast anyone can ask.
invite_attempts = SlidingWindowLimiter(max_requests=20, window_seconds=3600)

# Per person claiming: a code is short enough to guess at, and this keeps a
# guesser to a few tries an hour.
join_attempts = SlidingWindowLimiter(max_requests=10, window_seconds=3600)


def _open_links(db: Session, plan_id: str, now: datetime) -> list[MealPlanInviteLinkModel]:
    return (
        db.query(MealPlanInviteLinkModel)
        .filter(
            MealPlanInviteLinkModel.meal_plan_id == plan_id,
            MealPlanInviteLinkModel.claimed_at.is_(None),
            MealPlanInviteLinkModel.revoked_at.is_(None),
            MealPlanInviteLinkModel.expires_at > now,
        )
        .order_by(MealPlanInviteLinkModel.created_at)
        .all()
    )


def _link_view(link: MealPlanInviteLinkModel) -> InviteLink:
    return InviteLink(
        code=link.code, link=link_for(link.code),
        created_at=link.created_at, expires_at=link.expires_at,
    )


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
                _, limit = owner_terms(db, owner_id)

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

    # ── The owner's side ─────────────────────────────────────────────────────

    def list_members(self, db: Session, current_user: dict):
        plan = db.query(MealPlanModel).filter(
            MealPlanModel.user_id == current_user["user_id"]
        ).first()
        if plan is None:
            return _not_found(PlanMembersResponse, "You do not have a meal plan to share yet.")
        sync_sharing(db, plan)

        rows = (
            db.query(MealPlanShareModel, UserModel)
            .join(UserModel, UserModel.id == MealPlanShareModel.user_id)
            .filter(MealPlanShareModel.meal_plan_id == plan.id)
            .order_by(MealPlanShareModel.created_at)
            .all()
        )
        shares = [share for share, _ in rows]
        can_share, limit = owner_terms(db, plan.user_id)
        seats = seats_taken(shares)

        # Only people who are, or could still become, members. Declined and
        # departed rows stay in the table so a re-invite reuses them.
        visible = [
            _member_view(share, user) for share, user in rows
            if effective_status(share) in (ShareStatus.PENDING.value, ShareStatus.ACCEPTED.value)
        ]
        return PlanMembersResponse(
            status="success",
            message=f"{len(visible)} people",
            payload=PlanMembersPayload(
                meal_plan_id=plan.id,
                seats_used=seats,
                seats_total=limit,
                paused=is_paused(can_share, seats, limit),
                members=visible,
            ),
        )

    def remove_member(self, db: Session, request: ShareRef, current_user: dict):
        """Take someone off the plan, or withdraw an invite they have not answered.

        Allowed while paused: removing people is how an owner over their limit
        gets back within it.
        """
        found = self._owners_share(db, request.share_id, current_user["user_id"])
        if found is None:
            return _not_found(ShareChangeResponse)
        share, plan, member = found

        current = effective_status(share)
        if current not in (ShareStatus.PENDING.value, ShareStatus.ACCEPTED.value):
            return _conflict(ShareChangeResponse, "They are not on your plan.")

        share.status = ShareStatus.REVOKED.value
        share.responded_at = datetime.utcnow()
        share.expires_at = None
        forget_plan(db, member.id, plan.id)
        # A withdrawn invite should not stay answerable in their inbox.
        alerts.mark_acted(db, member.id, AlertType.PLAN_INVITE, share_id=share.id)
        sync_members(db, plan)
        db.commit()

        # Back within the limit, perhaps, which resumes sharing.
        sync_sharing(db, plan)

        if current == ShareStatus.ACCEPTED.value:
            owner = db.get(UserModel, plan.user_id)
            alerts.notify(
                db, member.id, AlertType.MEMBER_REMOVED,
                title=f"You were removed from {owner.username}'s meal plan",
                body="Your own plan, and anything else shared with you, is unchanged.",
                data={"share_id": share.id, "meal_plan_id": plan.id},
            )
        db.refresh(share)
        return ShareChangeResponse(
            status="success", message="Removed", payload=_member_view(share, member)
        )

    def set_role(self, db: Session, request: ShareRoleRequest, current_user: dict):
        found = self._owners_share(db, request.share_id, current_user["user_id"])
        if found is None:
            return _not_found(ShareChangeResponse)
        share, plan, member = found

        if effective_status(share) not in (ShareStatus.PENDING.value, ShareStatus.ACCEPTED.value):
            return _conflict(ShareChangeResponse, "They are not on your plan.")
        if request.role == ShareRole.EDITOR and plan_is_paused(db, plan):
            return _conflict(
                ShareChangeResponse,
                "Sharing is paused on your plan, so nobody can be given editing. "
                "Renew, or remove people until you are within your plan's limit.",
            )

        share.role = request.role.value
        db.commit()
        db.refresh(share)
        return ShareChangeResponse(
            status="success", message=f"Now a {share.role}", payload=_member_view(share, member)
        )

    def _owners_share(self, db: Session, share_id: str, owner_id: str):
        row = (
            db.query(MealPlanShareModel, MealPlanModel, UserModel)
            .join(MealPlanModel, MealPlanModel.id == MealPlanShareModel.meal_plan_id)
            .join(UserModel, UserModel.id == MealPlanShareModel.user_id)
            .filter(MealPlanShareModel.id == share_id, MealPlanModel.user_id == owner_id)
            .first()
        )
        return tuple(row) if row else None

    # ── Invite links ─────────────────────────────────────────────────────────

    def create_link(self, db: Session, current_user: dict):
        """A one-use code for the caller's plan, to send as a link or show as a QR."""
        owner_id = current_user["user_id"]
        plan = db.query(MealPlanModel).filter(MealPlanModel.user_id == owner_id).first()
        if plan is None:
            return _not_found(InviteLinkResponse, "Save a meal plan before inviting anyone to it.")

        now = datetime.utcnow()
        shares = db.query(MealPlanShareModel).filter(MealPlanShareModel.meal_plan_id == plan.id).all()
        if is_admin(current_user.get("role")):
            limit = ELITE_MAX_SHARED_USERS
        else:
            _, limit = owner_terms(db, owner_id)
        if seats_taken(shares, now) >= limit:
            return _conflict(
                InviteLinkResponse,
                "Every seat on your plan is taken. Remove someone, or withdraw an invite, first.",
            )
        if len(_open_links(db, plan.id, now)) >= MAX_OPEN_LINKS:
            return _conflict(
                InviteLinkResponse,
                f"You already have {MAX_OPEN_LINKS} invite links out. Cancel one you no longer need.",
            )

        # A clash is a one in a trillion chance; try again rather than fail.
        for _ in range(5):
            code = new_link_code()
            if not db.query(MealPlanInviteLinkModel).filter(MealPlanInviteLinkModel.code == code).first():
                break
        link = MealPlanInviteLinkModel(
            meal_plan_id=plan.id, code=code, created_by=owner_id,
            created_at=now, expires_at=now + LINK_TTL,
        )
        db.add(link)
        db.commit()
        return InviteLinkResponse(status="success", message="Link ready", payload=_link_view(link))

    def list_links(self, db: Session, current_user: dict):
        plan = db.query(MealPlanModel).filter(
            MealPlanModel.user_id == current_user["user_id"]
        ).first()
        if plan is None:
            return InviteLinksResponse(status="success", message="No plan yet", payload=[])
        links = _open_links(db, plan.id, datetime.utcnow())
        return InviteLinksResponse(
            status="success", message=f"{len(links)} open", payload=[_link_view(l) for l in links],
        )

    def revoke_link(self, db: Session, request: InviteCodeRequest, current_user: dict):
        code = normalise_code(request.code)
        link = (
            db.query(MealPlanInviteLinkModel)
            .join(MealPlanModel, MealPlanModel.id == MealPlanInviteLinkModel.meal_plan_id)
            .filter(
                MealPlanInviteLinkModel.code == code,
                MealPlanModel.user_id == current_user["user_id"],
            )
            .first()
        )
        if link is None:
            return _not_found(InviteLinkResponse, "That invite link was not found.")
        if link.claimed_at is None and link.revoked_at is None:
            link.revoked_at = datetime.utcnow()
            db.commit()
        return InviteLinkResponse(status="success", message="Cancelled", payload=_link_view(link))

    def join(self, db: Session, request: InviteCodeRequest, current_user: dict):
        """Claim a code: the caller joins the plan as a viewer, no answer needed.

        Opening the link is the answer. Anything that would have stopped an
        emailed invite stops this too: a full or paused plan, or your own.
        """
        user_id = current_user["user_id"]
        retry_after = join_attempts.check(user_id)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many tries. Please wait a while and try again.",
                headers={"Retry-After": str(max(1, int(retry_after) + 1))},
            )

        now = datetime.utcnow()
        code = normalise_code(request.code)
        row = (
            db.query(MealPlanInviteLinkModel, MealPlanModel)
            .join(MealPlanModel, MealPlanModel.id == MealPlanInviteLinkModel.meal_plan_id)
            .filter(MealPlanInviteLinkModel.code == code)
            .first()
        )
        if row is None:
            return _not_found(JoinResponse, "That invite code isn't right. Check it and try again.")
        link, plan = row
        owner = db.get(UserModel, plan.user_id)

        if str(plan.user_id) == str(user_id):
            return _conflict(JoinResponse, "That's an invite to your own plan. Send it to someone else.")

        share = db.query(MealPlanShareModel).filter(
            MealPlanShareModel.meal_plan_id == plan.id,
            MealPlanShareModel.user_id == user_id,
        ).first()
        joined = JoinedPlan(
            share_id=share.id if share else "", meal_plan_id=plan.id,
            owner=owner.username, plan_type=plan.plan_type or "personal",
        )
        if share is not None and effective_status(share, now) == ShareStatus.ACCEPTED.value:
            # Already in; the link stays unused for someone else.
            return JoinResponse(status="success", message=f"You're already on {owner.username}'s plan", payload=joined)

        if link.revoked_at is not None or link.claimed_at is not None:
            return _conflict(JoinResponse, "This invite has already been used. Ask for a new one.")
        if link.expires_at <= now:
            return _conflict(JoinResponse, "This invite has expired. Ask for a new one.")
        if plan_is_paused(db, plan):
            return _conflict(JoinResponse, f"Sharing on {owner.username}'s plan is paused, so nobody can join right now.")

        shares = db.query(MealPlanShareModel).filter(MealPlanShareModel.meal_plan_id == plan.id).all()
        _, limit = owner_terms(db, plan.user_id)
        # Their own pending invite is a seat they already hold.
        held = 1 if share is not None and effective_status(share, now) == ShareStatus.PENDING.value else 0
        if seats_taken(shares, now) - held >= limit:
            return _conflict(JoinResponse, f"{owner.username}'s plan is full. Ask them to make room.")

        if share is None:
            share = MealPlanShareModel(
                meal_plan_id=plan.id, user_id=user_id, invited_by=link.created_by,
                role=ShareRole.VIEWER.value, created_at=now,
            )
            db.add(share)
        share.status = ShareStatus.ACCEPTED.value
        share.responded_at = now
        share.expires_at = None
        db.flush()
        link.claimed_by = user_id
        link.claimed_at = now
        alerts.mark_acted(db, user_id, AlertType.PLAN_INVITE, share_id=share.id)
        sync_members(db, plan)
        db.commit()

        member = db.get(UserModel, user_id)
        alerts.notify(
            db, owner.id, AlertType.INVITE_ACCEPTED,
            title=f"{member.username} joined your meal plan",
            body="They used your invite link. Turn on editing from Share plan if they should change it too.",
            data={"share_id": share.id, "meal_plan_id": plan.id},
        )
        joined.share_id = share.id
        return JoinResponse(status="success", message=f"You've joined {owner.username}'s plan", payload=joined)

    # ── The member's side ────────────────────────────────────────────────────

    def accept(self, db: Session, request: ShareRef, current_user: dict):
        found = self._members_share(db, request.share_id, current_user["user_id"])
        if found is None:
            return _not_found(ShareChangeResponse)
        share, plan, owner = found

        current = effective_status(share)
        if current == ShareStatus.ACCEPTED.value:
            return ShareChangeResponse(
                status="success", message="Already accepted",
                payload=_member_view(share, db.get(UserModel, share.user_id)),
            )
        if current != ShareStatus.PENDING.value:
            alerts.mark_acted(db, share.user_id, AlertType.PLAN_INVITE, share_id=share.id)
            db.commit()
            message = (
                "This invite has expired. Ask them to send it again."
                if current == ShareStatus.EXPIRED.value
                else "This invite is no longer open."
            )
            return _conflict(ShareChangeResponse, message)

        share.status = ShareStatus.ACCEPTED.value
        share.responded_at = datetime.utcnow()
        share.expires_at = None
        alerts.mark_acted(db, share.user_id, AlertType.PLAN_INVITE, share_id=share.id)
        sync_members(db, plan)
        db.commit()

        member = db.get(UserModel, share.user_id)
        alerts.notify(
            db, owner.id, AlertType.INVITE_ACCEPTED,
            title=f"{member.username} joined your meal plan",
            body="They can see your week now. Turn on editing from Share plan if they should change it too.",
            data={"share_id": share.id, "meal_plan_id": plan.id},
        )
        db.refresh(share)
        return ShareChangeResponse(
            status="success", message="Accepted", payload=_member_view(share, member)
        )

    def decline(self, db: Session, request: ShareRef, current_user: dict):
        found = self._members_share(db, request.share_id, current_user["user_id"])
        if found is None:
            return _not_found(ShareChangeResponse)
        share, plan, owner = found

        member = db.get(UserModel, share.user_id)
        alerts.mark_acted(db, share.user_id, AlertType.PLAN_INVITE, share_id=share.id)
        if effective_status(share) != ShareStatus.PENDING.value:
            db.commit()
            return ShareChangeResponse(
                status="success", message="Nothing to decline", payload=_member_view(share, member)
            )

        share.status = ShareStatus.DECLINED.value
        share.responded_at = datetime.utcnow()
        share.expires_at = None
        db.commit()

        # Into the owner's inbox, without a push: a no is not urgent.
        alerts.notify(
            db, owner.id, AlertType.INVITE_DECLINED,
            title=f"{member.username} declined your invite",
            body="Their seat on your plan is free again.",
            data={"share_id": share.id, "meal_plan_id": plan.id},
            send_push=False,
        )
        db.refresh(share)
        return ShareChangeResponse(
            status="success", message="Declined", payload=_member_view(share, member)
        )

    def leave(self, db: Session, request: ShareRef, current_user: dict):
        found = self._members_share(db, request.share_id, current_user["user_id"])
        if found is None:
            return _not_found(ShareChangeResponse)
        share, plan, owner = found

        if share.status != ShareStatus.ACCEPTED.value:
            return _conflict(ShareChangeResponse, "You are not on this plan.")

        share.status = ShareStatus.LEFT.value
        share.responded_at = datetime.utcnow()
        forget_plan(db, share.user_id, plan.id)
        sync_members(db, plan)
        db.commit()

        member = db.get(UserModel, share.user_id)
        alerts.notify(
            db, owner.id, AlertType.MEMBER_LEFT,
            title=f"{member.username} left your meal plan",
            body="Their seat on your plan is free again.",
            data={"share_id": share.id, "meal_plan_id": plan.id},
            send_push=False,
        )
        db.refresh(share)
        return ShareChangeResponse(
            status="success", message="Left", payload=_member_view(share, member)
        )

    def shared_with_me(self, db: Session, current_user: dict):
        """Every plan the caller is an accepted member of, ready to show.

        A paused plan comes back as it was when sharing stopped.
        """
        try:
            rows = (
                db.query(MealPlanShareModel, MealPlanModel, UserModel)
                .join(MealPlanModel, MealPlanModel.id == MealPlanShareModel.meal_plan_id)
                .join(UserModel, UserModel.id == MealPlanModel.user_id)
                .filter(
                    MealPlanShareModel.user_id == current_user["user_id"],
                    MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
                )
                .order_by(MealPlanShareModel.responded_at)
                .all()
            )
            plans = []
            for share, plan, owner in rows:
                week = shared_week(db, plan)
                paused = plan.sharing_paused_at is not None
                plans.append(SharedPlan(
                    share_id=share.id,
                    meal_plan_id=plan.id,
                    owner_id=str(owner.id),
                    owner=owner.username,
                    role=share.role,
                    can_edit=share.role == ShareRole.EDITOR.value and not paused,
                    paused=paused,
                    meal_plan=week,
                ))
            return SharedPlansResponse(
                status="success", message=f"{len(plans)} shared plans", payload=plans
            )
        except Exception:
            logger.exception("Error loading shared meal plans")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=SharedPlansResponse(
                    status="error", message="Could not load plans shared with you", payload=""
                ).model_dump(),
            )

    def _members_share(self, db: Session, share_id: str, member_id: str):
        row = (
            db.query(MealPlanShareModel, MealPlanModel, UserModel)
            .join(MealPlanModel, MealPlanModel.id == MealPlanShareModel.meal_plan_id)
            .join(UserModel, UserModel.id == MealPlanModel.user_id)
            .filter(MealPlanShareModel.id == share_id, MealPlanShareModel.user_id == member_id)
            .first()
        )
        return tuple(row) if row else None
