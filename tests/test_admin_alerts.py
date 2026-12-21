"""What admins are alerted to, and what is left alone."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from controllers.helpers import admin_alerts as alerts
from controllers.helpers.billing import underpaid_reason
from models.admin_alert_model import AdminAlertModel
from models.ai_usage_model import AiUsageModel
from models.audit_log_model import AuditLogModel
from models.auth_event_model import AuthEventModel
from models.models import Base
from models.payment_history_model import PaymentHistoryModel
from models.user_model import UserModel
from utils.enums import PaymentMethod, PaymentStatus

NOW = datetime(2026, 12, 21, 9)


@pytest.fixture
def sessions():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False)  # as connect.SessionLocal is


@pytest.fixture
def db(sessions):
    with sessions() as session:
        session.add_all([UserModel(id=u, username=u, email=f"{u}@x.ke", role="admin" if u == "boss" else "user")
                         for u in ("ann", "ben", "cat", "boss")])
        session.commit()
        yield session


def ago(minutes):
    return NOW - timedelta(minutes=minutes)


def fail(db, user="ann", *minutes, reason="wrong_password", name="login_failed", ip="1.1.1.1"):
    db.add_all([AuthEventModel(user_id=user, event=name, method="password", reason=reason,
                               ip_address=ip, created_at=ago(m)) for m in minutes])
    db.commit()


def pay(db, user, minutes, status=PaymentStatus.FAILED, reason=None, request="r", amount=400):
    payment = PaymentHistoryModel(
        user_id=user, payment_method=PaymentMethod.MPESA, payment_status=status, amount=amount,
        failure_reason=reason, created_at=ago(minutes),
        provider_request_id=f"{request}-{user}-{minutes}" if request else None)
    db.add(payment)
    db.commit()
    return payment


def stored(db):
    return db.scalars(select(AdminAlertModel).order_by(AdminAlertModel.id)).all()


# ── runs ──

def test_five_wrong_passwords_are_one_alert(db):
    fail(db, "ann", 1, 2, 3, 4)
    assert alerts.sweep(db, NOW) == []
    fail(db, "ann", 0)
    (alert,) = alerts.sweep(db, NOW)
    assert (alert.kind, alert.user_id, alert.times, alert.severity) == ("failed_logins", "ann", 5, "warning")
    assert (alert.first_seen_at, alert.last_seen_at) == (ago(4), NOW)


def test_the_same_spread_over_a_day_is_not(db):
    fail(db, "ann", 5, 60, 120, 180, 240, 300)
    assert alerts.sweep(db, NOW) == []


def test_a_run_that_goes_on_updates_its_alert(db):
    fail(db, "ann", 0, 1, 2, 3, 4)
    alerts.sweep(db, NOW)
    fail(db, "ann", -15, -30)  # still to come
    assert alerts.sweep(db, NOW + timedelta(minutes=31)) == []
    (alert,) = stored(db)
    # Counted from the start, though the start has left the window.
    assert (alert.times, alert.first_seen_at, alert.last_seen_at) == (7, ago(4), ago(-30))


def test_sweeping_again_changes_nothing(db):
    fail(db, "ann", 0, 1, 2, 3, 4)
    alerts.sweep(db, NOW)
    assert alerts.sweep(db, NOW + timedelta(minutes=5)) == []
    assert [a.times for a in stored(db)] == [5]


def test_after_one_is_resolved_only_new_failures_count(db):
    fail(db, "ann", 5, 6, 7, 8, 9)
    (alert,) = alerts.sweep(db, ago(5))
    alert.resolved_at = ago(4)
    db.commit()
    fail(db, "ann", 1, 2)
    assert alerts.sweep(db, NOW) == []
    fail(db, "ann", 0, 0, 0)
    (again,) = alerts.sweep(db, NOW)
    assert (again.id != alert.id, again.times) == (True, 5)


def test_a_new_run_days_later_is_a_new_alert_even_if_the_old_one_was_left(db):
    fail(db, "ann", 0, 1, 2, 3, 4)
    alerts.sweep(db, NOW)
    later = 3 * 24 * 60
    fail(db, "ann", *(-later - i for i in range(5)))
    assert len(alerts.sweep(db, ago(-later - 5))) == 1
    assert [a.times for a in stored(db)] == [5, 5]


def test_an_admins_account_is_urgent_and_getting_in_is_mentioned(db):
    fail(db, "boss", 1, 2, 3, 4, 5)
    db.add(AuthEventModel(user_id="boss", event="login", method="password", created_at=NOW))
    db.commit()
    (alert,) = alerts.sweep(db, NOW)
    assert alert.severity == "urgent"
    assert "then signed in" in alert.body


def test_someone_suspended_who_keeps_trying_is_not_a_guesser(db):
    fail(db, "ann", *range(8), reason="suspended")
    assert alerts.sweep(db, NOW) == []


def test_wrong_reset_codes(db):
    fail(db, "ann", *range(5), reason="invalid_code", name="password_reset_failed")
    assert [a.kind for a in alerts.sweep(db, NOW)] == ["reset_failures"]


def test_one_address_trying_many_accounts(db):
    fail(db, None, *([1] * 14), reason="unknown_account")
    for user in ("ann", "ben", "cat"):
        fail(db, user, 1, 2)
    fail(db, "ann", 1, ip="2.2.2.2")
    (alert,) = alerts.sweep(db, NOW)
    assert (alert.kind, alert.times, alert.details) == ("address", 20, {"ip_address": "1.1.1.1"})
    assert "3 known accounts and some unknown names" in alert.body


# ── single events ──

def change_role(db, to, minutes=10):
    db.add(AuditLogModel(actor_id="boss", action="update", entity_type="user", entity_id="ann",
                         changes={"role": {"from": "user", "to": to}}, created_at=ago(minutes)))
    db.commit()


def test_role_changes_are_reported_once(db):
    change_role(db, "admin")
    db.add(AuditLogModel(actor_id="boss", action="update", entity_type="user", entity_id="ann",
                         changes={"suspended_at": {"from": None, "to": "x"}}, created_at=ago(9)))
    db.commit()
    (alert,) = alerts.sweep(db, NOW)
    assert (alert.title, alert.severity) == ("ann was made an admin", "urgent")
    alert.resolved_at = NOW
    db.commit()
    assert alerts.sweep(db, NOW + timedelta(days=1)) == []
    change_role(db, "user", 0)
    assert [a.severity for a in alerts.sweep(db, NOW)] == ["warning"]


def test_an_underpayment_is_urgent_and_an_ordinary_failure_is_not_reported(db):
    pay(db, "ann", 10, reason=underpaid_reason(100.0, 400.0))
    pay(db, "ben", 10, reason="Request cancelled by user")
    (alert,) = alerts.sweep(db, NOW)
    assert (alert.kind, alert.user_id, alert.severity) == ("underpaid", "ann", "urgent")
    assert alert.body.startswith("Paid 100 but 400 was due.")


def test_a_payment_mpesa_never_answered_closes_itself_if_it_settles(db):
    payment = pay(db, "ann", 90, PaymentStatus.PENDING)
    pay(db, "ben", 30, PaymentStatus.PENDING)  # not long enough to say
    pay(db, "cat", 90, PaymentStatus.PENDING, request=None)  # M-PESA was never asked
    (alert,) = alerts.sweep(db, NOW)
    assert (alert.kind, alert.user_id) == ("no_answer", "ann")
    assert alerts.sweep(db, NOW) == [] and alert.resolved_at is None
    payment.payment_status = PaymentStatus.COMPLETED
    db.commit()
    alerts.sweep(db, NOW)
    assert (alert.resolved_at, alert.resolved_by) == (NOW, None)


# ── things failing for everyone ──

def test_most_payments_failing_for_several_people(db):
    for i, user in enumerate(("ann", "ben", "cat", "ann", "ben")):
        pay(db, user, i + 1, reason="timeout")
    pay(db, "cat", 7, PaymentStatus.COMPLETED)
    assert [a.kind for a in alerts.sweep(db, NOW)] == ["payments_failing"]


def test_one_customer_retrying_is_not_an_outage(db):
    for i in range(8):
        pay(db, "ann", i, reason="cancelled")
    assert alerts.sweep(db, NOW) == []


def test_failures_among_plenty_of_successes_are_normal(db):
    for i, user in enumerate(("ann", "ben", "cat", "ann", "ben")):
        pay(db, user, i + 1, reason="cancelled")
        pay(db, user, i + 20, PaymentStatus.COMPLETED)
    assert alerts.sweep(db, NOW) == []


def test_the_assistant_failing(db):
    db.add_all([AiUsageModel(user_id="ann", model="m", ok=False, created_at=ago(i)) for i in range(5)])
    db.commit()
    assert [a.kind for a in alerts.sweep(db, NOW)] == ["assistant_failing"]


# ── running it ──

def test_one_broken_check_does_not_silence_the_others(db, monkeypatch):
    def broken(db, now):
        raise RuntimeError("no")

    monkeypatch.setattr(alerts, "CHECKS", [broken, *alerts.CHECKS])
    fail(db, "ann", *range(5))
    assert len(alerts.sweep(db, NOW)) == 1


def test_email_goes_only_where_told_and_names_are_escaped(db, monkeypatch):
    from services.email_services import EmailService

    sent = []
    monkeypatch.setattr(EmailService, "_send_email", lambda self, *a: sent.append(a))
    db.get(UserModel, "ann").username = "<b>ann"
    db.commit()
    fail(db, "ann", *range(5))
    new = alerts.sweep(db, NOW)
    monkeypatch.delenv("ADMIN_ALERT_EMAILS", raising=False)
    alerts.email(new)
    assert sent == []
    monkeypatch.setenv("ADMIN_ALERT_EMAILS", "a@x.ke, b@x.ke,")
    alerts.email([])
    assert sent == []
    alerts.email(new)
    assert [m[0] for m in sent] == ["a@x.ke", "b@x.ke"]
    assert "&lt;b&gt;ann" in sent[0][2] and "<b>ann" not in sent[0][2]


def test_old_alerts_are_purged_with_the_sign_in_history(db, monkeypatch):
    fail(db, "ann", *range(5))
    alerts.sweep(db, NOW)
    monkeypatch.setenv("AUTH_EVENT_RETENTION_DAYS", "0")
    assert alerts.purge(db, NOW + timedelta(days=400)) == 0
    monkeypatch.setenv("AUTH_EVENT_RETENTION_DAYS", "30")
    assert alerts.purge(db, NOW + timedelta(days=29)) == 0
    assert alerts.purge(db, NOW + timedelta(days=31)) == 1


# ── the API ──

@pytest.fixture
def client(db, sessions):
    from routes import admin_routes

    def new_session():
        with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(admin_routes.router)
    app.dependency_overrides[admin_routes.get_db_connection] = new_session
    return TestClient(app)


def auth(name="boss", role="admin"):
    from utils.jwt_utils import create_access_token

    return {"Authorization": f"Bearer {create_access_token({'user_id': name, 'username': name, 'role': role})}"}


def test_listing_resolving_and_reopening(client, db):
    fail(db, "ann", *range(5))
    change_role(db, "admin", 60)
    alerts.sweep(db, NOW)
    page = client.get("/admin/alerts", headers=auth()).json()
    # Urgent first, though the other is more recent.
    assert [a["kind"] for a in page["items"]] == ["role_change", "failed_logins"]
    assert page["items"][0]["actor_name"] == "boss" and page["items"][0]["username"] == "ann"
    assert page["items"][0]["last_seen_at"].endswith("Z")
    assert client.get("/admin/alerts/count", headers=auth()).json() == {"open": 2, "urgent": 1}

    url = f"/admin/alerts/{page['items'][0]['id']}/resolution"
    assert client.put(url, headers=auth()).json()["resolved_by"] == "boss"
    assert client.put(url, headers=auth("cat")).json()["resolved_by"] == "boss"
    assert client.get("/admin/alerts/count", headers=auth()).json() == {"open": 1, "urgent": 0}
    assert client.get("/admin/alerts?resolved=true", headers=auth()).json()["total"] == 1
    assert client.delete(url, headers=auth()).json()["resolved_at"] is None
    assert client.put("/admin/alerts/999/resolution", headers=auth()).status_code == 404


def test_sign_ins_can_be_narrowed_to_an_address(client, db):
    fail(db, "ann", 1)
    fail(db, "ben", 1, ip="2.2.2.2")
    page = client.get("/admin/auth-events?ip_address=2.2.2.2", headers=auth()).json()
    assert [e["username"] for e in page["items"]] == ["ben"]


def test_only_admins_can_see_them(client):
    assert client.get("/admin/alerts").status_code == 401
    assert client.get("/admin/alerts", headers=auth("ann", "user")).status_code == 403
