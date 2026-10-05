"""Reminders to take a blend, and to keep a streak alive.

Runs every five minutes in the app's scheduler. Each run looks back
``LOOKBACK`` for anything that fell due, so a late or skipped run still
catches up. The claim log in ``blend_notifications`` makes the overlap
harmless: a reminder already sent is not sent again.

What fires, all in Nairobi time:

* **Pre-workout**: ``PRE_LEAD`` before the profile's training time, if pre is
  one of their slots, a pre blend exists for their goal (weight loss has none),
  and nothing pre has been logged that day.
* **Post-workout**: when the session should be ending (training time plus
  typical session length), if nothing post has been logged that day. That is
  the start of the 30-minute window the card talks about.
* **Streak at risk**: at ``STREAK_NUDGE_AT``, once a day, while a streak exists
  and the week has at most one day to spare. This one needs no training time.

Slot reminders only go out on the athlete's training days. With none set,
they run every day until the week's target is met, and then stop. Someone who
has hit their target and did not say when they train is not nagged.

Only athletes with live Athlete-0 access and reminders switched on are
considered. A lapsed subscriber is not reminded about a feature they cannot
log against.
"""

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from controllers.helpers.billing import load_subscription
from controllers.helpers.blend_delivery import NAIROBI, to_local
from controllers.helpers.blend_dosing import BlendDosing
from controllers.helpers.blend_notifications import (
    Message,
    notify,
    reminder_message,
    streak_risk_message,
)
from controllers.helpers.blend_streak import StreakStatus
from controllers.helpers.feature_access import Access, Feature, access_to
from models.athlete_profile_model import AthleteProfileModel
from models.blend_log_model import BlendLogModel

logger = logging.getLogger(__name__)

PRE_LEAD = timedelta(minutes=45)
LOOKBACK = timedelta(minutes=15)
STREAK_NUDGE_AT = time(8, 0)

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

Due = Tuple[str, str, Message]  # (kind, dedupe key, message)


def plan_reminders(
    profile,
    logged: Dict[date, Set[str]],
    streak: StreakStatus,
    now_local: datetime,
    blend_names: Dict[str, Optional[str]],
) -> List[Due]:
    """Everything due for one athlete in the window ending at ``now_local``.

    ``logged`` maps a Nairobi date to the slots logged on it. Pure.
    """
    since = now_local - LOOKBACK

    def due(at: datetime) -> bool:
        return since < at <= now_local

    out: List[Due] = []
    today = now_local.date()
    slots = set(profile.preferred_slots or [])
    days = set(profile.training_days or [])

    if profile.training_time is not None:
        # Yesterday too: a late session's post reminder can land after midnight.
        for day in (today - timedelta(days=1), today):
            if days:
                if _WEEKDAYS[day.weekday()] not in days:
                    continue
            elif streak.met_this_week:
                continue

            start = datetime.combine(day, profile.training_time, tzinfo=NAIROBI)
            done = logged.get(day, set())

            if "pre" in slots and blend_names.get("pre") and "pre" not in done and due(start - PRE_LEAD):
                out.append((
                    "blend_pre", f"{day.isoformat()}:pre",
                    reminder_message("pre", blend_names["pre"], int(PRE_LEAD.total_seconds() // 60)),
                ))

            end = start + timedelta(minutes=profile.typical_session_minutes or 60)
            if "post" in slots and "post" not in done and due(end):
                out.append((
                    "blend_post", f"{day.isoformat()}:post",
                    reminder_message("post", blend_names.get("post"), 0),
                ))

    if streak.at_risk and due(datetime.combine(today, STREAK_NUDGE_AT, tzinfo=NAIROBI)):
        out.append(("streak_risk", today.isoformat(), streak_risk_message(streak)))

    return out


def _logged_slots(db: Session, user_id: str, since_local: date) -> Dict[date, Set[str]]:
    since_utc = (
        datetime.combine(since_local, time.min, tzinfo=NAIROBI)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )
    rows = (
        db.query(BlendLogModel.consumed_at, BlendLogModel.slot)
        .filter(BlendLogModel.user_id == user_id, BlendLogModel.consumed_at >= since_utc)
        .all()
    )
    out: Dict[date, Set[str]] = {}
    for consumed_at, slot in rows:
        out.setdefault(to_local(consumed_at).date(), set()).add(slot)
    return out


def run_blend_reminders(db: Session, now: Optional[datetime] = None) -> int:
    """One sweep. Returns how many pushes this run sent."""
    # Imported here: AthleteController imports the notification helpers, which
    # this module also feeds.
    from controllers.athlete_controller import AthleteController

    now = now or datetime.utcnow()
    now_local = to_local(now)
    sent = 0

    profiles = (
        db.query(AthleteProfileModel)
        .filter(
            AthleteProfileModel.is_active == True,  # noqa: E712
            AthleteProfileModel.blend_reminders_enabled == True,  # noqa: E712
        )
        .all()
    )
    for profile in profiles:
        try:
            if access_to(load_subscription(db, profile.user_id), Feature.ATHLETE_ZERO) != Access.FULL:
                continue

            streak = AthleteController.streak(db, profile.user_id, now)
            logged = _logged_slots(db, profile.user_id, now_local.date() - timedelta(days=1))
            names = {
                slot: BlendDosing.select_blend_name(slot, profile.training_focus, profile.body_goal)
                for slot in ("pre", "post")
            }
            for kind, key, message in plan_reminders(profile, logged, streak, now_local, names):
                if notify(db, profile.user_id, kind, key, message):
                    sent += 1
        except Exception:
            db.rollback()
            logger.warning("Blend reminders failed for user %s", profile.user_id, exc_info=True)

    return sent


def blend_reminder_job() -> None:
    """The scheduler's entry point: its own session, never raises."""
    from connect import SessionLocal

    db = SessionLocal()
    try:
        sent = run_blend_reminders(db)
        if sent:
            logger.info("Blend reminders: %s sent", sent)
    except Exception:
        logger.exception("Blend reminder sweep failed")
    finally:
        db.close()
