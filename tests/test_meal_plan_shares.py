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
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.meal_plan_share_schema import ShareInviteRequest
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
        MealPlanShareModel.__table__, AlertModel.__table__,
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


def test_the_route_is_gated_on_the_owners_feature(monkeypatch):
    import importlib
    import sys
    import types

    stub = types.ModuleType("connect")
    stub.SessionLocal = lambda: None
    monkeypatch.setitem(sys.modules, "connect", stub)
    routes = importlib.import_module("routes.meal_plan_share_routes")

    [route] = routes.router.routes
    gates = [d.call for d in route.dependant.dependencies if hasattr(d.call, "feature")]
    assert [(g.feature.value, g.write) for g in gates] == [("shared_meal_plans", True)]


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
