"""The weekly blend streak, and the reminders that protect it.

The streak arithmetic and the reminder planner are pure and tested directly.
One sweep runs end to end against an in-memory database, to show the claim
log stops a second run (or a second worker) repeating a push.
"""

import types
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.athlete_controller import AthleteController
from controllers.helpers import push
from controllers.helpers.blend_delivery import NAIROBI
from controllers.helpers.blend_reminders import plan_reminders, run_blend_reminders
from controllers.helpers.blend_streak import streak_status, week_key, weekly_target
from models.athlete_profile_model import AthleteProfileModel
from models.blend_log_model import BlendLogModel
from models.blend_notification_log_model import BlendNotificationLogModel
from models.food_model import FoodModel
from models.membership_model import MembershipModel
from models.models import Base
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from utils.enums import BillingCycle, MembershipType, SubscriptionStatus

USER = "11111111-1111-4111-8111-111111111111"

# Wednesday 7 October 2026; the week began Monday the 5th.
WED = date(2026, 10, 7)


def days(*offsets_from_monday, weeks_ago=0):
    monday = date(2026, 10, 5) - timedelta(weeks=weeks_ago)
    return [monday + timedelta(days=o) for o in offsets_from_monday]


# ---------------------------------------------------------------------------
# Streak arithmetic
# ---------------------------------------------------------------------------


def test_no_logs_no_streak():
    s = streak_status([], 3, WED)
    assert (s.weeks, s.days_this_week, s.remaining, s.days_left) == (0, 0, 3, 5)
    assert not s.at_risk


def test_completed_weeks_count_and_this_week_joins_once_met():
    history = days(0, 2, 4, weeks_ago=2) + days(1, 3, 5, weeks_ago=1)
    s = streak_status(history, 3, WED)
    assert s.weeks == 2 and not s.met_this_week

    s = streak_status(history + days(0, 1, 2), 3, WED)
    assert s.weeks == 3 and s.met_this_week


def test_two_blends_on_one_day_are_one_training_day():
    s = streak_status(days(0, 0, 1), 3, WED)
    assert s.days_this_week == 2


def test_a_short_week_breaks_the_streak():
    history = days(0, 2, 4, weeks_ago=3) + days(0, weeks_ago=2) + days(1, 3, 5, weeks_ago=1)
    assert streak_status(history, 3, WED).weeks == 1


def test_at_risk_when_at_most_one_day_to_spare():
    last_week = days(0, 2, 4, weeks_ago=1)
    # Friday, nothing yet this week: 3 needed, 3 days left.
    assert streak_status(last_week, 3, date(2026, 10, 9)).at_risk
    # Wednesday, nothing yet: 3 needed, 5 left. Plenty of room.
    assert not streak_status(last_week, 3, WED).at_risk
    # Saturday, nothing yet: 3 needed, 2 left. Already lost, so no nudge.
    assert not streak_status(last_week, 3, date(2026, 10, 10)).at_risk


@pytest.mark.parametrize("sessions, target", [(None, 3), (0, 3), (4, 4), (14, 7)])
def test_weekly_target_follows_the_profile(sessions, target):
    assert weekly_target(sessions) == target


# ---------------------------------------------------------------------------
# Reminder planning
# ---------------------------------------------------------------------------


def profile(**overrides):
    return types.SimpleNamespace(**{
        "training_time": time(18, 0),
        "typical_session_minutes": 60,
        "preferred_slots": ["pre", "post"],
        "training_days": [],
        **overrides,
    })


def at(d, hh, mm=0):
    return datetime.combine(d, time(hh, mm), tzinfo=NAIROBI)


NAMES = {"pre": "Kiini", "post": "Nguvu"}
QUIET = streak_status([], 3, WED)


def kinds(planned):
    return [kind for kind, _, _ in planned]


def test_pre_reminder_45_minutes_before_training():
    assert kinds(plan_reminders(profile(), {}, QUIET, at(WED, 17, 15), NAMES)) == ["blend_pre"]
    # Outside the look-back window either side: nothing.
    assert plan_reminders(profile(), {}, QUIET, at(WED, 17, 10), NAMES) == []
    assert plan_reminders(profile(), {}, QUIET, at(WED, 17, 35), NAMES) == []


def test_post_reminder_when_the_session_ends():
    planned = plan_reminders(profile(), {}, QUIET, at(WED, 19, 5), NAMES)
    assert kinds(planned) == ["blend_post"]
    assert planned[0][1] == "2026-10-07:post"
    assert "Nguvu" in planned[0][2][1]


def test_no_reminder_for_a_slot_already_logged():
    logged = {WED: {"pre"}}
    assert plan_reminders(profile(), logged, QUIET, at(WED, 17, 15), NAMES) == []


def test_no_pre_reminder_when_the_goal_has_no_pre_blend():
    names = {"pre": None, "post": "Mizani"}
    assert plan_reminders(profile(), {}, QUIET, at(WED, 17, 15), names) == []


def test_only_on_training_days_when_they_are_set():
    p = profile(training_days=["mon", "thu"])
    assert plan_reminders(p, {}, QUIET, at(WED, 17, 15), NAMES) == []
    thu = WED + timedelta(days=1)
    assert kinds(plan_reminders(p, {}, QUIET, at(thu, 17, 15), NAMES)) == ["blend_pre"]


def test_without_training_days_reminders_stop_once_the_week_is_met():
    met = streak_status(days(0, 1, 2), 3, WED)
    assert plan_reminders(profile(), {}, met, at(WED, 17, 15), NAMES) == []


def test_late_session_post_reminder_after_midnight():
    p = profile(training_time=time(23, 30), typical_session_minutes=60)
    thu = WED + timedelta(days=1)
    planned = plan_reminders(p, {}, QUIET, at(thu, 0, 35), NAMES)
    assert [(k, key) for k, key, _ in planned] == [("blend_post", "2026-10-07:post")]


def test_streak_nudge_at_eight_while_at_risk_even_without_a_training_time():
    fri = date(2026, 10, 9)
    risky = streak_status(days(0, 2, 4, weeks_ago=1), 3, fri)
    planned = plan_reminders(profile(training_time=None), {}, risky, at(fri, 8, 0), NAMES)
    assert kinds(planned) == ["streak_risk"]
    title, body = planned[0][2]
    assert title == "Keep your 1-week streak"
    assert body == "3 blend days to go by Sunday, and 3 days left to do it."


# ---------------------------------------------------------------------------
# One sweep, end to end
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        FoodModel.__table__, UserMetricsModel.__table__, AthleteProfileModel.__table__,
        BlendLogModel.__table__, BlendNotificationLogModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(push, "send_push",
                        lambda db, uid, title, body, data=None: sent.append((uid, title)) or True)
    return sent


def utc(d, hh, mm=0):
    return datetime.combine(d, time(hh, mm)) - timedelta(hours=3)


def subscribe(db, *, live=True):
    elite = MembershipModel(
        membership_type=MembershipType.ELITE, membership_name="Utakula Elite",
        membership_price=800, billing_cycle=BillingCycle.MONTHLY,
        features={"athlete_zero": True},
    )
    db.add(elite)
    db.flush()
    end = datetime.utcnow() + timedelta(days=10 if live else -10)
    db.add(SubscriptionModel(
        user_id=USER, membership_id=elite.id, subscription_status=SubscriptionStatus.ACTIVE,
        subscription_start_date=end - timedelta(days=30), subscription_end_date=end,
        trial_used=False,
    ))
    db.add(AthleteProfileModel(
        user_id=USER, training_focus="general", sessions_per_week=3,
        typical_session_minutes=60, preferred_slots=["pre", "post"], body_goal="MAINTENANCE",
        allergies=[], medical_conditions=[], dietary_restrictions=[],
        training_time=time(18, 0), training_days=[], blend_reminders_enabled=True,
    ))
    db.commit()


def test_sweep_sends_each_reminder_once(db, pushes):
    subscribe(db)
    assert run_blend_reminders(db, now=utc(WED, 17, 15)) == 1
    # The next run overlaps the same window; the claim stops a repeat.
    assert run_blend_reminders(db, now=utc(WED, 17, 20)) == 0
    assert pushes == [(USER, "Training in 45 minutes?")]


def test_sweep_skips_lapsed_subscribers(db, pushes):
    subscribe(db, live=False)
    assert run_blend_reminders(db, now=utc(WED, 17, 15)) == 0


def test_sweep_respects_the_switch(db, pushes):
    subscribe(db)
    db.query(AthleteProfileModel).one().blend_reminders_enabled = False
    db.commit()
    assert run_blend_reminders(db, now=utc(WED, 17, 15)) == 0


def test_hitting_the_weekly_target_is_celebrated_once(db, pushes, monkeypatch):
    subscribe(db)
    for day in days(0, 1, 2):
        db.add(BlendLogModel(
            user_id=USER, blend_food_id="b", slot="post", scale=1.0,
            consumed_at=utc(day, 19), kcal=1, protein_g=1, carbs_g=1, fat_g=1, fiber_g=1,
        ))
    db.commit()

    import controllers.athlete_controller as module

    class Frozen(datetime):
        @classmethod
        def utcnow(cls):
            return utc(WED, 20)

    monkeypatch.setattr(module, "datetime", Frozen)
    controller = AthleteController()
    controller._celebrate_streak(db, USER)
    controller._celebrate_streak(db, USER)

    assert pushes == [(USER, "Weekly blend target hit")]
    claimed = db.query(BlendNotificationLogModel).one()
    assert claimed.dedupe_key == week_key(WED) == "2026-W41"
