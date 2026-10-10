"""The in-app inbox: written before the push, scoped to its owner."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from controllers.alert_controller import AlertController
from controllers.helpers import alerts, push
from models.alert_model import AlertModel
from models.models import Base
from models.user_model import UserModel
from schemas.alert_schema import AlertListRequest, AlertMarkReadRequest
from utils.enums import AlertType

ME = {"user_id": "u-me"}
THEM = {"user_id": "u-them"}


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(bind=engine, tables=[UserModel.__table__, AlertModel.__table__])
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id=ME["user_id"], username="me", email="me@x.ke", device_token="tok"),
        UserModel(id=THEM["user_id"], username="them", email="them@x.ke"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(push, "send_push",
                        lambda db, uid, title, body, data=None: sent.append((uid, title, data)) or True)
    return sent


controller = AlertController()


def invite(db, user=ME, share_id="s1", send_push=True):
    return alerts.notify(db, user["user_id"], AlertType.PLAN_INVITE, "Invite", "Join my plan",
                         {"share_id": share_id}, send_push=send_push)


def test_notify_stores_the_alert_and_pushes_it(db, pushes):
    alert = invite(db)

    assert db.get(AlertModel, alert.id).alert_type == "plan_invite"
    [(uid, title, data)] = pushes
    assert uid == ME["user_id"] and title == "Invite"
    assert data == {"kind": "alert", "alert_id": alert.id, "alert_type": "plan_invite", "share_id": "s1"}


def test_a_failed_push_still_leaves_the_alert(db, monkeypatch):
    monkeypatch.setattr(push, "send_push", lambda *a, **k: False)
    invite(db)
    assert controller.unread_count(db, ME).payload.unread == 1


def test_inbox_is_newest_first_and_only_mine(db):
    first = invite(db, share_id="s1", send_push=False)
    first.created_at = datetime.utcnow() - timedelta(hours=1)
    db.commit()
    second = invite(db, share_id="s2", send_push=False)
    invite(db, user=THEM, share_id="s3", send_push=False)

    payload = controller.list_alerts(db, AlertListRequest(), ME).payload
    assert [a.id for a in payload] == [second.id, first.id]

    older = controller.list_alerts(db, AlertListRequest(before=second.created_at), ME).payload
    assert [a.id for a in older] == [first.id]


def test_marking_read_ignores_other_peoples_alerts(db):
    mine = invite(db, send_push=False)
    theirs = invite(db, user=THEM, send_push=False)

    marked = controller.mark_read(db, AlertMarkReadRequest(alert_ids=[mine.id, theirs.id]), ME).payload
    assert [a.id for a in marked] == [mine.id]
    assert db.get(AlertModel, theirs.id).read_at is None
    assert controller.unread_count(db, ME).payload.unread == 0
    assert controller.list_alerts(db, AlertListRequest(unread_only=True), ME).payload == []


def test_mark_all_read_counts_down_to_zero(db):
    invite(db, share_id="s1", send_push=False)
    invite(db, share_id="s2", send_push=False)
    assert controller.unread_count(db, ME).payload.unread == 2

    controller.mark_all_read(db, ME)
    assert controller.unread_count(db, ME).payload.unread == 0


def test_mark_acted_closes_only_the_matching_invite(db):
    answered = invite(db, share_id="s1", send_push=False)
    other = invite(db, share_id="s2", send_push=False)

    assert alerts.mark_acted(db, ME["user_id"], AlertType.PLAN_INVITE, share_id="s1") == 1
    db.commit()

    assert db.get(AlertModel, answered.id).acted_at is not None
    assert db.get(AlertModel, answered.id).read_at is not None
    assert db.get(AlertModel, other.id).acted_at is None
