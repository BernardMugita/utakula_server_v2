"""Joining a meal plan with a code: one use, within the owner's seats."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers import meal_plan_share_controller as module
from controllers.helpers import push
from controllers.helpers.meal_plan_shares import LINK_ALPHABET, link_for, normalise_code
from controllers.meal_plan_share_controller import MealPlanShareController
from models.alert_model import AlertModel
from models.meal_plan_invite_link_model import MealPlanInviteLinkModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.membership_model import MembershipModel
from models.models import Base
from models.notification_model import NotificationModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.meal_plan_share_schema import InviteCodeRequest, ShareInviteRequest
from utils.enums import BillingCycle, MembershipType, SubscriptionStatus

OWNER = {"user_id": "u-owner", "role": "user"}
ANN = {"user_id": "u-ann", "role": "user"}
BEN = {"user_id": "u-ben", "role": "user"}

controller = MealPlanShareController()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        MealPlanModel.__table__, MealPlanShareModel.__table__, MealPlanInviteLinkModel.__table__,
        AlertModel.__table__, NotificationModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add(UserModel(id=OWNER["user_id"], username="owner", email="owner@x.ke"))
    for name in ("ann", "ben"):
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
    module.join_attempts.reset()


def subscribe(db, limit, *, ends_in=timedelta(days=20)):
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
        subscription_end_date=datetime.utcnow() + ends_in,
    ))
    db.commit()


@pytest.fixture
def plan(db):
    plan = MealPlanModel(user_id=OWNER["user_id"], members=[], meal_plan=[])
    db.add(plan)
    db.commit()
    return plan


def new_link(db):
    return controller.create_link(db, OWNER).payload


def join(db, code, user=ANN):
    return controller.join(db, InviteCodeRequest(code=code), user)


def status_of(response):
    return getattr(response, "status_code", 200)


def test_codes_are_easy_to_read_and_pasted_links_still_work():
    assert not set("01ILO") & set(LINK_ALPHABET)
    assert normalise_code(" ab3d-ef7h ") == "AB3DEF7H"
    assert normalise_code(link_for("AB3DEF7H")) == "AB3DEF7H"


def test_a_link_joins_someone_without_an_answer_step(db, plan):
    subscribe(db, limit=1)
    link = new_link(db)
    assert link.link == f"utakula://join/{link.code}"

    response = join(db, link.link)

    assert response.payload.owner == "owner"
    share = db.query(MealPlanShareModel).one()
    assert (share.user_id, share.status, share.role) == ("u-ann", "accepted", "viewer")
    assert plan.members == ["u-ann"]
    alert = db.query(AlertModel).filter(AlertModel.user_id == OWNER["user_id"]).one()
    assert alert.alert_type == "invite_accepted"


def test_a_link_is_used_once(db, plan):
    subscribe(db, limit=6)
    link = new_link(db)
    join(db, link.code)

    response = join(db, link.code, BEN)
    assert status_of(response) == 409
    # The first person opening it again is told they are in, not refused.
    assert join(db, link.code).status == "success"


def test_a_link_cannot_take_a_seat_that_is_not_there(db, plan):
    subscribe(db, limit=1)
    link = new_link(db)
    controller.invite(db, ShareInviteRequest(emails=["ben@x.ke"]), OWNER)

    assert status_of(join(db, link.code)) == 409
    assert status_of(controller.create_link(db, OWNER)) == 409


def test_someone_already_invited_by_email_can_use_a_link_instead(db, plan):
    subscribe(db, limit=1)
    link = new_link(db)
    controller.invite(db, ShareInviteRequest(emails=["ann@x.ke"]), OWNER)

    join(db, link.code)

    share = db.query(MealPlanShareModel).one()
    assert share.status == "accepted"
    invite = db.query(AlertModel).filter(AlertModel.alert_type == "plan_invite").one()
    assert invite.acted_at is not None


def test_expired_revoked_and_unknown_codes_are_refused(db, plan):
    subscribe(db, limit=6)
    old, cancelled = new_link(db), new_link(db)
    row = db.query(MealPlanInviteLinkModel).filter_by(code=old.code).one()
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    controller.revoke_link(db, InviteCodeRequest(code=cancelled.code), OWNER)

    assert status_of(join(db, old.code)) == 409
    assert status_of(join(db, cancelled.code)) == 409
    assert status_of(join(db, "ZZZZ2222")) == 404
    assert [l.code for l in controller.list_links(db, OWNER).payload] == []


def test_the_owner_cannot_join_their_own_plan(db, plan):
    subscribe(db, limit=1)
    assert status_of(join(db, new_link(db).code, OWNER)) == 409


def test_nobody_joins_a_paused_plan(db, plan):
    subscribe(db, limit=1)
    link = new_link(db)
    db.query(SubscriptionModel).one().subscription_end_date = datetime.utcnow() - timedelta(days=1)
    db.commit()

    assert status_of(join(db, link.code)) == 409


def test_only_a_few_links_can_be_out_at_once(db, plan):
    subscribe(db, limit=6)
    for _ in range(module.MAX_OPEN_LINKS):
        new_link(db)
    assert status_of(controller.create_link(db, OWNER)) == 409


def test_only_the_owner_can_cancel_a_link(db, plan):
    subscribe(db, limit=1)
    link = new_link(db)
    assert status_of(controller.revoke_link(db, InviteCodeRequest(code=link.code), ANN)) == 404


def test_guessing_codes_is_slowed_down(db, plan):
    for _ in range(10):
        join(db, "ZZZZ2222")
    with pytest.raises(HTTPException) as refused:
        join(db, "ZZZZ2222")
    assert refused.value.status_code == 429
