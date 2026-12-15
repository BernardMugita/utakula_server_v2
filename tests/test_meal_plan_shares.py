"""Inviting people to a meal plan: only your own plan, within your seats."""

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers import meal_plan_share_controller as module
from controllers.helpers import push
from controllers.helpers.meal_plan_shares import effective_status, seats_taken
from controllers.meal_plan_share_controller import MealPlanShareController
from models.alert_model import AlertModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.membership_model import MembershipModel
from models.models import Base
from models.notification_model import NotificationModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.meal_plan_share_schema import ShareInviteRequest, ShareRef, ShareRoleRequest
from utils.enums import BillingCycle, MembershipType, ShareStatus, SubscriptionStatus

OWNER = {"user_id": "u-owner", "role": "user"}

controller = MealPlanShareController()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        MealPlanModel.__table__, MealPlanDayModel.__table__,
        MealPlanShareModel.__table__, AlertModel.__table__, NotificationModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add(UserModel(id=OWNER["user_id"], username="owner", email="owner@x.ke"))
    for name in ("ann", "ben", "cat"):
        session.add(UserModel(id=f"u-{name}", username=name, email=f"{name}@x.ke"))
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(push, "send_push", lambda *a, **k: True)
    module.invite_attempts.reset()


def subscribe(db, limit):
    membership = MembershipModel(
        membership_type=MembershipType.PLUS, membership_name="Plus",
        membership_price=600, billing_cycle=BillingCycle.MONTHLY,
        features={"shared_meal_plans": True, "max_shared_users": limit},
    )
    db.add(membership)
    db.flush()
    db.add(SubscriptionModel(
        user_id=OWNER["user_id"], membership_id=membership.id,
        subscription_status=SubscriptionStatus.ACTIVE,
        subscription_end_date=datetime.utcnow() + timedelta(days=20),
    ))
    db.commit()


@pytest.fixture
def plan(db):
    plan = MealPlanModel(user_id=OWNER["user_id"], members=[], meal_plan=[])
    db.add(plan)
    db.commit()
    return plan


def invite(db, *emails, user=OWNER):
    return controller.invite(db, ShareInviteRequest(emails=list(emails)), user)


def outcomes(response):
    return {r.email: r.outcome.value for r in response.payload.results}


def test_invite_creates_a_pending_share_and_an_alert(db, plan):
    subscribe(db, limit=1)
    response = invite(db, "Ann@X.ke ")

    assert outcomes(response) == {"ann@x.ke": "invited"}
    share = db.query(MealPlanShareModel).one()
    assert (share.user_id, share.status, share.role) == ("u-ann", "pending", "viewer")
    assert share.expires_at > datetime.utcnow() + timedelta(days=13)

    alert = db.query(AlertModel).one()
    assert alert.user_id == "u-ann" and alert.alert_type == "plan_invite"
    assert alert.data["share_id"] == share.id
    # Pending is not membership: the legacy column only ever lists accepted.
    assert plan.members == []


def test_plus_owner_gets_one_seat(db, plan):
    subscribe(db, limit=1)
    response = invite(db, "ann@x.ke", "ben@x.ke")

    assert outcomes(response) == {"ann@x.ke": "invited", "ben@x.ke": "limit_reached"}
    assert (response.payload.seats_used, response.payload.seats_total) == (1, 1)


def test_unknown_self_and_repeat_invites_are_reported_not_duplicated(db, plan):
    subscribe(db, limit=6)
    invite(db, "ann@x.ke")
    response = invite(db, "ann@x.ke", "owner@x.ke", "nobody@x.ke")

    assert outcomes(response) == {
        "ann@x.ke": "already_invited", "owner@x.ke": "self", "nobody@x.ke": "not_found",
    }
    assert db.query(MealPlanShareModel).count() == 1
    assert db.query(AlertModel).count() == 1


def test_an_expired_invite_frees_its_seat_and_can_be_resent(db, plan):
    subscribe(db, limit=1)
    invite(db, "ann@x.ke")
    share = db.query(MealPlanShareModel).one()
    share.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    assert effective_status(share) == "expired"
    assert outcomes(invite(db, "ben@x.ke")) == {"ben@x.ke": "invited"}

    # Ann's seat went to Ben; asking her again is over the limit.
    assert outcomes(invite(db, "ann@x.ke")) == {"ann@x.ke": "limit_reached"}


def test_a_declined_member_can_be_asked_again_on_the_same_row(db, plan):
    subscribe(db, limit=1)
    invite(db, "ann@x.ke")
    share = db.query(MealPlanShareModel).one()
    share.status = ShareStatus.DECLINED.value
    db.commit()

    assert outcomes(invite(db, "ann@x.ke")) == {"ann@x.ke": "invited"}
    assert db.query(MealPlanShareModel).one().status == "pending"


def test_without_a_plan_there_is_nothing_to_share(db):
    subscribe(db, limit=1)
    response = invite(db, "ann@x.ke")
    assert response.status_code == 404


def test_admins_get_the_household_limit(db, plan):
    response = invite(db, "ann@x.ke", "ben@x.ke", "cat@x.ke", user={**OWNER, "role": "admin"})
    assert set(outcomes(response).values()) == {"invited"}


def test_invites_are_rate_limited_per_owner(db, plan, monkeypatch):
    subscribe(db, limit=6)
    monkeypatch.setattr(module.invite_attempts, "check", lambda key: 30.0)
    with pytest.raises(HTTPException) as raised:
        invite(db, "ann@x.ke")
    assert raised.value.status_code == 429


def test_seats_count_pending_and_accepted_only():
    now = datetime.utcnow()

    def share(status, expires=None):
        return MealPlanShareModel(status=status, expires_at=expires)

    shares = [
        share("accepted"), share("pending", now + timedelta(days=1)),
        share("pending", now - timedelta(days=1)), share("declined"), share("left"),
    ]
    assert seats_taken(shares, now) == 2


def test_owner_routes_are_gated_and_member_routes_are_free(monkeypatch):
    import importlib
    import sys
    import types

    stub = types.ModuleType("connect")
    stub.SessionLocal = lambda: None
    monkeypatch.setitem(sys.modules, "connect", stub)
    routes = importlib.import_module("routes.meal_plan_share_routes")

    gates = {}
    for route in routes.router.routes:
        found = [d.call for d in route.dependant.dependencies if hasattr(d.call, "feature")]
        gates[route.path.removeprefix("/meal_plans/shares/")] = (
            (found[0].feature.value, found[0].write) if found else None
        )

    assert gates == {
        "invite": ("shared_meal_plans", True),
        "set_role": ("shared_meal_plans", True),
        # A lapsed owner can still see and remove people, to get back in limit.
        "members": ("shared_meal_plans", False),
        "remove": ("shared_meal_plans", False),
        # Being invited costs nothing.
        "accept": None,
        "decline": None,
        "leave": None,
        "shared_with_me": None,
        "links/create": ("shared_meal_plans", True),
        # Seeing and cancelling links only takes access away.
        "links/list": ("shared_meal_plans", False),
        "links/revoke": ("shared_meal_plans", False),
        # Joining with a code is free, like accepting an invite.
        "join": None,
    }


# ---------------------------------------------------------------------------
# Answering, leaving, managing
# ---------------------------------------------------------------------------

ANN = {"user_id": "u-ann", "role": "user"}
BEN = {"user_id": "u-ben", "role": "user"}


def invited(db, plan, who="ann", limit=6):
    if not db.query(SubscriptionModel).count():
        subscribe(db, limit=limit)
    invite(db, f"{who}@x.ke")
    return db.query(MealPlanShareModel).filter_by(user_id=f"u-{who}").one()


def ref(share):
    return ShareRef(share_id=share.id)


def alerts_for(db, user_id, kind):
    return db.query(AlertModel).filter_by(user_id=user_id, alert_type=kind).all()


def test_accepting_joins_the_plan_closes_the_invite_and_tells_the_owner(db, plan):
    share = invited(db, plan)

    response = controller.accept(db, ref(share), ANN)

    assert response.payload.status == "accepted"
    db.refresh(plan)
    assert plan.members == ["u-ann"]
    [invite_alert] = alerts_for(db, "u-ann", "plan_invite")
    assert invite_alert.acted_at is not None
    assert len(alerts_for(db, OWNER["user_id"], "invite_accepted")) == 1


def test_only_the_invitee_can_answer(db, plan):
    share = invited(db, plan)
    assert controller.accept(db, ref(share), BEN).status_code == 404
    assert controller.accept(db, ref(share), OWNER).status_code == 404


def test_an_expired_invite_cannot_be_accepted(db, plan):
    share = invited(db, plan)
    share.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()

    response = controller.accept(db, ref(share), ANN)
    assert response.status_code == 409
    assert alerts_for(db, "u-ann", "plan_invite")[0].acted_at is not None


def test_declining_frees_the_seat_quietly(db, plan, monkeypatch):
    pushed = []
    monkeypatch.setattr(push, "send_push", lambda db, uid, *a, **k: pushed.append(uid) or True)
    share = invited(db, plan, limit=1)
    pushed.clear()

    controller.decline(db, ref(share), ANN)

    assert db.get(MealPlanShareModel, share.id).status == "declined"
    assert len(alerts_for(db, OWNER["user_id"], "invite_declined")) == 1
    assert pushed == []  # inbox only
    assert outcomes(invite(db, "ben@x.ke")) == {"ben@x.ke": "invited"}


def test_leaving_drops_them_from_members(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)

    controller.leave(db, ref(share), ANN)

    db.refresh(plan)
    assert plan.members == []
    assert len(alerts_for(db, OWNER["user_id"], "member_left")) == 1
    assert controller.leave(db, ref(share), ANN).status_code == 409


def test_the_owner_removes_a_member_and_they_are_told(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)

    controller.remove_member(db, ref(share), OWNER)

    db.refresh(plan)
    assert plan.members == []
    assert db.get(MealPlanShareModel, share.id).status == "revoked"
    assert len(alerts_for(db, "u-ann", "member_removed")) == 1


def test_withdrawing_an_invite_closes_it_in_their_inbox(db, plan):
    share = invited(db, plan)
    controller.remove_member(db, ref(share), OWNER)

    assert alerts_for(db, "u-ann", "plan_invite")[0].acted_at is not None
    assert alerts_for(db, "u-ann", "member_removed") == []
    assert controller.accept(db, ref(share), ANN).status_code == 409


def test_nobody_else_can_manage_the_owners_members(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)
    assert controller.remove_member(db, ref(share), BEN).status_code == 404
    assert controller.set_role(db, ShareRoleRequest(share_id=share.id, role="editor"), ANN).status_code == 404


def test_members_list_shows_current_and_pending_only(db, plan):
    ann = invited(db, plan)
    controller.accept(db, ref(ann), ANN)
    ben = invited(db, plan, "ben")
    controller.decline(db, ref(ben), BEN)
    invited(db, plan, "cat")

    payload = controller.list_members(db, OWNER).payload
    assert {(m.username, m.status) for m in payload.members} == {("ann", "accepted"), ("cat", "pending")}
    assert (payload.seats_used, payload.seats_total, payload.paused) == (2, 6, False)


def test_editing_is_switched_on_per_member(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)

    response = controller.set_role(db, ShareRoleRequest(share_id=share.id, role="editor"), OWNER)
    assert response.payload.role == "editor"


def test_over_the_limit_the_plan_is_paused_and_editing_cannot_be_granted(db, plan):
    """An Elite household after a move down to Plus."""
    share = invited(db, plan, limit=6)
    controller.accept(db, ref(share), ANN)
    controller.accept(db, ref(invited(db, plan, "ben")), BEN)
    db.query(MembershipModel).one().features = {"shared_meal_plans": True, "max_shared_users": 1}
    db.commit()

    assert controller.list_members(db, OWNER).payload.paused is True
    response = controller.set_role(db, ShareRoleRequest(share_id=share.id, role="editor"), OWNER)
    assert response.status_code == 409

    # Removing someone is allowed, and brings them back within it.
    controller.remove_member(db, ref(share), OWNER)
    assert controller.list_members(db, OWNER).payload.paused is False


def test_a_lapsed_owner_pauses_the_plan(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)
    sub = db.query(SubscriptionModel).one()
    sub.subscription_status = SubscriptionStatus.EXPIRED
    sub.subscription_end_date = datetime.utcnow() - timedelta(days=1)
    db.commit()

    assert controller.list_members(db, OWNER).payload.paused is True


def test_shared_with_me_lists_accepted_plans_with_what_i_can_do(db, plan):
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)
    controller.set_role(db, ShareRoleRequest(share_id=share.id, role="editor"), OWNER)
    invited(db, plan, "ben")  # pending, so not Ben's yet

    [shared] = controller.shared_with_me(db, ANN).payload
    assert (shared.owner, shared.role, shared.can_edit, shared.paused) == ("owner", "editor", True, False)
    assert controller.shared_with_me(db, BEN).payload == []


# ---------------------------------------------------------------------------
# Carrying the members JSON over
# ---------------------------------------------------------------------------


def test_migration_carries_real_members_over_as_accepted(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import sqlalchemy as sa

    path = next(Path("alembic/versions").glob("*_meal_plan_shares.py"))
    spec = importlib.util.spec_from_file_location("shares_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (user_id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(sa.text(
            "CREATE TABLE meal_plan (meal_plan_id VARCHAR(36) PRIMARY KEY, user_id VARCHAR(36), members JSON)"
        ))
        for uid in ("owner", "ann", "ben"):
            conn.execute(sa.text("INSERT INTO users VALUES (:u)"), {"u": uid})
        conn.execute(sa.text("INSERT INTO meal_plan VALUES ('p1', 'owner', :m)"),
                     {"m": json.dumps(["ann", "ann", "owner", "ghost", "ben"])})

        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()

        rows = conn.execute(sa.text(
            "SELECT meal_plan_id, user_id, invited_by, status, role FROM meal_plan_shares ORDER BY user_id"
        )).all()

    assert [tuple(r) for r in rows] == [
        ("p1", "ann", "owner", "accepted", "viewer"),
        ("p1", "ben", "owner", "accepted", "viewer"),
    ]


# ---------------------------------------------------------------------------
# Editing a shared plan
# ---------------------------------------------------------------------------


def _week(kcal):
    days = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]
    return [
        {"day": day, "meal_plan": {"breakfast": [], "lunch": [], "supper": []}, "total_calories": kcal}
        for day in days
    ]


@pytest.fixture
def planner(db):
    from controllers.new_meal_plan_controller import MealPlanController
    from models.food_feedback_model import FoodFeedbackModel
    from models.meal_plan_food_item_model import MealPlanFoodItemModel
    from models.meal_plan_meal_model import MealPlanMealModel

    Base.metadata.create_all(bind=db.get_bind(), tables=[
        MealPlanMealModel.__table__, MealPlanFoodItemModel.__table__, FoodFeedbackModel.__table__,
    ])
    return MealPlanController()


def save(planner, db, user, kcal, meal_plan_id=None):
    from schemas.meal_plan_schema import MealPlanUpdate
    from utils.jwt_utils import create_access_token

    token = create_access_token(user)
    body = MealPlanUpdate(meal_plan=_week(kcal), meal_plan_id=meal_plan_id)
    return planner.update_user_meal_plan(db, body, f"Bearer {token}")


@pytest.fixture
def shared(db, plan):
    plan.meal_plan = _week(1800)
    db.commit()
    share = invited(db, plan)
    controller.accept(db, ref(share), ANN)
    return share


def test_a_viewer_cannot_change_the_plan(db, plan, planner, shared):
    response = save(planner, db, ANN, 2000, meal_plan_id=plan.id)
    assert response.status_code == 403
    db.refresh(plan)
    assert plan.meal_plan[0]["total_calories"] == 1800


def test_an_editor_changes_the_owners_plan_not_their_own(db, plan, planner, shared):
    controller.set_role(db, ShareRoleRequest(share_id=shared.id, role="editor"), OWNER)

    response = save(planner, db, ANN, 2000, meal_plan_id=plan.id)

    assert response["status"] == "success"
    db.refresh(plan)
    assert plan.meal_plan[0]["total_calories"] == 2000
    [update] = alerts_for(db, OWNER["user_id"], "plan_updated")
    assert update.title == "ann changed your meal plan"


def test_a_paused_plan_refuses_its_editors(db, plan, planner, shared):
    controller.set_role(db, ShareRoleRequest(share_id=shared.id, role="editor"), OWNER)
    db.query(MembershipModel).one().features = {"shared_meal_plans": True, "max_shared_users": 0}
    db.commit()

    assert save(planner, db, ANN, 2000, meal_plan_id=plan.id).status_code == 409


def test_a_stranger_cannot_reach_a_plan_by_id(db, plan, planner, shared):
    assert save(planner, db, BEN, 2000, meal_plan_id=plan.id).status_code == 404


def test_the_owners_saves_reach_members_once_until_read(db, plan, planner, shared):
    save(planner, db, OWNER, 1900)
    save(planner, db, OWNER, 2000)

    [update] = alerts_for(db, "u-ann", "plan_updated")
    assert update.title == "owner updated their meal plan"

    update.read_at = datetime.utcnow()
    db.commit()
    save(planner, db, OWNER, 2100)
    assert len(alerts_for(db, "u-ann", "plan_updated")) == 2
    # The owner is never told about their own change.
    assert alerts_for(db, OWNER["user_id"], "plan_updated") == []


# ---------------------------------------------------------------------------
# The active plan, and the plan reminders read
# ---------------------------------------------------------------------------


@pytest.fixture
def choices(db):
    from controllers.plan_choice_controller import PlanChoiceController

    return PlanChoiceController()


def choose(choices, db, user, what, meal_plan_id):
    from schemas.plan_choice_schema import PlanChoiceRequest

    method = choices.set_active if what == "active" else choices.set_reminder
    return method(db, PlanChoiceRequest(meal_plan_id=meal_plan_id), user)


@pytest.fixture
def anns_plan(db):
    mine = MealPlanModel(user_id="u-ann", members=[], meal_plan=[])
    db.add(mine)
    db.commit()
    return mine


def test_a_member_makes_the_shared_plan_active(db, plan, choices, shared, anns_plan):
    choice = choose(choices, db, ANN, "active", plan.id).payload

    assert (choice.own_meal_plan_id, choice.active_meal_plan_id) == (anns_plan.id, plan.id)
    # Reminders follow until pointed elsewhere.
    assert choice.reminder_meal_plan_id == plan.id
    assert choice.reminders_follow_active is True


def test_reminders_can_stay_on_the_members_own_plan(db, plan, choices, shared, anns_plan):
    choose(choices, db, ANN, "active", plan.id)
    choice = choose(choices, db, ANN, "reminder", anns_plan.id).payload

    assert (choice.active_meal_plan_id, choice.reminder_meal_plan_id) == (plan.id, anns_plan.id)
    assert choice.reminders_follow_active is False

    from controllers.helpers.plan_choice import reminder_plan
    assert reminder_plan(db, "u-ann").id == anns_plan.id


def test_a_plan_that_is_not_shared_with_you_cannot_be_chosen(db, plan, choices, shared):
    assert choose(choices, db, BEN, "active", plan.id).status_code == 404
    assert choose(choices, db, BEN, "reminder", plan.id).status_code == 404


def test_leaving_a_plan_takes_it_out_of_your_choices(db, plan, choices, shared, anns_plan):
    from controllers.helpers.plan_choice import reminder_plan

    choose(choices, db, ANN, "active", plan.id)
    choose(choices, db, ANN, "reminder", plan.id)

    controller.leave(db, ref(shared), ANN)

    choice = choices.get_choice(db, ANN).payload
    assert choice.active_meal_plan_id == anns_plan.id
    assert choice.reminder_meal_plan_id == anns_plan.id
    assert reminder_plan(db, "u-ann").id == anns_plan.id
    assert db.get(UserModel, "u-ann").active_meal_plan_id is None


def test_being_removed_does_the_same(db, plan, choices, shared, anns_plan):
    choose(choices, db, ANN, "active", plan.id)
    controller.remove_member(db, ref(shared), OWNER)
    assert choices.get_choice(db, ANN).payload.active_meal_plan_id == anns_plan.id


def test_a_stale_choice_falls_back_rather_than_to_nothing(db, plan, choices, shared, anns_plan):
    """A share ended some way that did not clear the choice."""
    choose(choices, db, ANN, "active", plan.id)
    db.get(MealPlanShareModel, shared.id).status = "revoked"
    db.commit()

    assert choices.get_choice(db, ANN).payload.active_meal_plan_id == anns_plan.id


def test_choosing_your_own_plan_is_stored_as_the_default(db, plan, choices, shared, anns_plan):
    choose(choices, db, ANN, "active", plan.id)
    choose(choices, db, ANN, "active", anns_plan.id)
    assert db.get(UserModel, "u-ann").active_meal_plan_id is None


# ---------------------------------------------------------------------------
# Sharing pauses; the plan does not
# ---------------------------------------------------------------------------


def lapse(db):
    sub = db.query(SubscriptionModel).one()
    sub.subscription_status = SubscriptionStatus.EXPIRED
    sub.subscription_end_date = datetime.utcnow() - timedelta(days=1)
    db.commit()


def renew(db):
    sub = db.query(SubscriptionModel).one()
    sub.subscription_status = SubscriptionStatus.ACTIVE
    sub.subscription_end_date = datetime.utcnow() + timedelta(days=30)
    db.commit()


@pytest.fixture
def weeks(monkeypatch):
    """Hydration stood in for by the plan's JSON, so a test can read which
    version of the week a member was shown."""
    from controllers import meal_plan_share_controller as shares

    monkeypatch.setattr(shares, "_hydrated_week", lambda db, plan: plan.meal_plan)


def kcal_seen_by(db, user):
    [plan] = controller.shared_with_me(db, user).payload
    return plan.meal_plan[0].total_calories, plan.paused


def test_a_lapsed_owner_keeps_editing_and_members_keep_the_old_week(
    db, plan, planner, shared, weeks
):
    lapse(db)

    # The owner's plan is free: their save goes through.
    assert save(planner, db, OWNER, 2400)["status"] == "success"
    db.refresh(plan)
    assert plan.meal_plan[0]["total_calories"] == 2400

    # Members see the week from before sharing stopped, not the new one.
    assert kcal_seen_by(db, ANN) == (1800, True)
    # And are not told about a change that does not reach them.
    assert alerts_for(db, "u-ann", "plan_updated") == []


def test_pausing_tells_owner_and_members_once(db, plan, planner, shared, weeks):
    lapse(db)
    save(planner, db, OWNER, 2400)
    save(planner, db, OWNER, 2500)
    controller.shared_with_me(db, ANN)

    [owner_alert] = alerts_for(db, OWNER["user_id"], "access_paused")
    assert owner_alert.data["reason"] == "lapsed"
    assert "keep changing it" in owner_alert.body
    assert len(alerts_for(db, "u-ann", "access_paused")) == 1


def test_renewing_resumes_with_the_latest_week(db, plan, planner, shared, weeks):
    lapse(db)
    save(planner, db, OWNER, 2400)
    assert kcal_seen_by(db, ANN) == (1800, True)

    renew(db)

    assert kcal_seen_by(db, ANN) == (2400, False)
    db.refresh(plan)
    assert plan.shared_snapshot is None and plan.sharing_paused_at is None
    assert len(alerts_for(db, "u-ann", "access_resumed")) == 1


def test_an_owner_over_the_limit_resumes_by_removing_someone(db, plan, planner, weeks):
    plan.meal_plan = _week(1800)
    db.commit()
    ann = invited(db, plan)
    controller.accept(db, ref(ann), ANN)
    controller.accept(db, ref(invited(db, plan, "ben")), BEN)
    db.query(MembershipModel).one().features = {"shared_meal_plans": True, "max_shared_users": 1}
    db.commit()

    save(planner, db, OWNER, 2400)
    assert kcal_seen_by(db, BEN)[1] is True
    assert alerts_for(db, OWNER["user_id"], "access_paused")[0].data["reason"] == "over_limit"

    controller.remove_member(db, ref(ann), OWNER)

    assert kcal_seen_by(db, BEN) == (2400, False)


def test_the_expiry_job_pauses_sharing_the_day_it_runs(db, plan, shared, weeks):
    from controllers.subscription_controller import SubscriptionController

    sub = db.query(SubscriptionModel).one()
    sub.subscription_status = SubscriptionStatus.CANCELLED
    sub.subscription_end_date = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    SubscriptionController().process_subscription_expiry(db)

    db.refresh(plan)
    assert plan.sharing_paused_at is not None
    assert len(alerts_for(db, "u-ann", "access_paused")) == 1


def test_a_plan_shared_with_nobody_pauses_without_alerts(db, plan, weeks):
    from controllers.meal_plan_share_controller import sync_sharing

    subscribe(db, limit=1)
    lapse(db)
    assert sync_sharing(db, plan) == "paused"
    assert db.query(AlertModel).count() == 0
