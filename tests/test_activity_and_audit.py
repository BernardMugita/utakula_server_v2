"""Sign-in history, last-active times, and the log of who changed what."""

import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import connect
import models  # noqa: F401  registers every model
from controllers import auth_controller as auth_module
from controllers.helpers import audit, auth_events
from models.audit_log_model import AuditLogModel
from models.auth_event_model import AuthEventModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.costing_model import CostItemModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.models import Base
from models.user_activity_day_model import UserActivityDayModel
from models.user_model import UserModel, pwd_context
from routes import admin_routes, athlete_routes, auth_routes, calorie_routes, food_routes, user_routes
from utils.enums import BlendOrderStatus
from utils.jwt_utils import create_access_token
from utils.request_context import RequestContextMiddleware

ADMIN = {"user_id": "u-admin", "username": "boss", "role": "admin"}
ANN = {"user_id": "u-ann", "username": "ann", "role": "user"}
AGENT = "UtakulaTest/1.0"
# Hashed once: bcrypt is slow on purpose, and every test makes these accounts.
SECRET1, SECRET2 = pwd_context.hash("secret1"), pwd_context.hash("secret2")


def auth(claims=ADMIN):
    return {"Authorization": f"Bearer {create_access_token(claims)}", "User-Agent": AGENT}


def food(id, name, **kw):
    f = FoodModel(id=id, name=name, macro_nutrient="Carbohydrate", meal_type=MealTypeEnum.BREAKFAST, **kw)
    f.calories = CalorieModel(total=100, breakdown={})
    return f


@pytest.fixture
def sessions():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    # As connect.SessionLocal is configured.
    return sessionmaker(bind=engine, autoflush=False)


@pytest.fixture
def db(sessions):
    session = sessions()
    session.add_all([
        UserModel(id="u-admin", username="boss", email="boss@x.ke", _password_hash=SECRET1, role="admin"),
        UserModel(id="u-ann", username="ann", email="ann@x.ke", _password_hash=SECRET2),
        UserModel(id="u-old", username="old", email="old@x.ke"),
        food("oats", "Oats"), food("milk", "Milk"), food("chia", "Chia"),
        food("nguvu", "Nguvu", role="blend", kit_price=Decimal("400"), reference_portion_grams=300),
    ])
    session.flush()
    session.add_all([
        FoodIngredientModel(food_id="nguvu", ingredient_id="oats", grams_per_reference=60),
        FoodIngredientModel(food_id="nguvu", ingredient_id="milk", grams_per_reference=240),
    ])
    session.commit()
    yield session
    session.close()


@pytest.fixture
def client(db, sessions, monkeypatch, real_role_check):
    monkeypatch.setattr(connect, "SessionLocal", sessions)
    monkeypatch.setattr(auth_module.email_service, "send_welcome_email", lambda *a: None)
    monkeypatch.setattr(auth_module.email_service, "send_OTP_via_SMTP", lambda *a: {"status": "success"})
    monkeypatch.setattr(auth_module, "generate_otp", lambda: "123456")
    auth_module.reset_attempts.reset()
    for limit in (auth_routes.signup_limit, auth_routes.login_limit, auth_routes.google_limit,
                  auth_routes.otp_request_limit, auth_routes.reset_limit):
        limit.limiter.reset()
    auth_events._last_touch.clear()

    def new_session():
        session = sessions()
        try:
            yield session
        finally:
            session.close()

    app = FastAPI()
    app.add_middleware(RequestContextMiddleware, on_identified=auth_events.touch)
    for module in (admin_routes, athlete_routes, auth_routes, calorie_routes, food_routes, user_routes):
        app.include_router(module.router)
        app.dependency_overrides[module.get_db_connection] = new_session
    return TestClient(app)


def events(db, **where):
    db.rollback()  # a fresh read, on MySQL too
    return db.scalars(select(AuthEventModel).filter_by(**where).order_by(AuthEventModel.id)).all()


def logged(db, **where):
    db.rollback()  # a fresh read, on MySQL too
    return db.scalars(select(AuditLogModel).filter_by(**where).order_by(AuditLogModel.id)).all()


def login(client, username="ann", password="secret2"):
    return client.post("/auth/authorize_account", json={"username": username, "password": password},
                       headers={"User-Agent": AGENT})


# ── sign-ins ──

def test_login_is_recorded_with_where_and_when(client, db):
    before = datetime.utcnow() - timedelta(seconds=1)
    updated = db.get(UserModel, "u-ann").updated_at
    assert login(client).status_code == 200

    [row] = events(db)
    assert (row.event, row.method, row.user_id) == ("login", "password", "u-ann")
    assert (row.ip_address, row.user_agent) == ("testclient", AGENT)
    assert row.created_at >= before
    ann = db.get(UserModel, "u-ann")
    assert ann.last_login_at >= before and ann.last_active_at >= before
    # Signing in changes none of the account's details.
    assert ann.updated_at == updated


def test_failed_logins_say_why_but_not_what_was_typed(client, db):
    assert login(client, password="nope").status_code == 401
    assert login(client, username="my-password-by-mistake").status_code == 400
    wrong, unknown = events(db)
    assert (wrong.user_id, wrong.reason) == ("u-ann", "wrong_password")
    assert (unknown.user_id, unknown.reason) == (None, "unknown_account")
    assert "mistake" not in repr(vars(unknown))
    assert db.get(UserModel, "u-ann").last_login_at is None


def test_a_login_survives_a_failure_to_record_it(client, db, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no table")

    monkeypatch.setattr(auth_events, "_stamp", broken)
    assert login(client).json()["status"] == "success"
    assert events(db) == []


def test_signup_stamps_the_account(client, db):
    response = client.post("/auth/create_account",
                           json={"username": "zed", "email": "zed@x.ke", "password": "pw"})
    assert response.json()["status"] == "success"
    zed = db.scalar(select(UserModel).where(UserModel.username == "zed"))
    assert zed.created_at is not None and zed.last_login_at is None
    assert [e.event for e in events(db)] == ["signup"]


def test_google_signup_then_login(client, db, monkeypatch):
    claims = {"sub": "g1", "email": "gee@x.ke", "name": "gee"}
    monkeypatch.setattr(auth_module.helpers, "decode_google_jwt", lambda token: {"status": "success", "data": claims})
    for _ in range(2):
        assert client.post("/auth/google_oauth_login", json={"token": "t"}).status_code == 200
    assert [(e.event, e.method) for e in events(db)] == [
        ("signup", "google"), ("login", "google"), ("login", "google")]


def test_linking_google_is_recorded(client, db, monkeypatch):
    claims = {"sub": "g2", "email": "ann@x.ke", "name": "ann"}
    monkeypatch.setattr(auth_module.helpers, "decode_google_jwt", lambda token: {"status": "success", "data": claims})
    client.post("/auth/google_oauth_login", json={"token": "t"})
    assert [e.event for e in events(db, user_id="u-ann")] == ["google_linked", "login"]


def test_password_reset_is_recorded(client, db):
    client.post("/auth/generate_otp", json={"email": "ann@x.ke"})
    body = {"email": "ann@x.ke", "new_password": "new", "otp": "000000"}
    assert client.post("/auth/reset_password", json=body).status_code == 400
    assert client.post("/auth/reset_password", json={**body, "otp": "123456"}).status_code == 200
    assert [e.event for e in events(db)] == [
        "password_reset_requested", "password_reset_failed", "password_reset_completed"]


def test_asking_for_a_reset_does_not_lock_the_account(client, db):
    assert client.post("/auth/generate_otp", json={"email": "ann@x.ke"}).status_code == 200
    assert login(client).status_code == 200
    # The code is not itself a way in, and the password changes only with it.
    assert login(client, password="123456").status_code == 401
    body = {"email": "ann@x.ke", "new_password": "new", "otp": "123456"}
    assert client.post("/auth/reset_password", json=body).status_code == 200
    assert login(client).status_code == 401
    assert login(client, password="new").status_code == 200
    # And it works once.
    assert client.post("/auth/reset_password", json={**body, "new_password": "x"}).status_code == 400


def test_old_events_are_purged(db, monkeypatch):
    now = datetime.utcnow()
    db.add_all([AuthEventModel(event="login", created_at=now - timedelta(days=d)) for d in (1, 89, 91)])
    db.commit()
    monkeypatch.setenv("AUTH_EVENT_RETENTION_DAYS", "0")
    assert auth_events.purge(db, now) == 0
    monkeypatch.delenv("AUTH_EVENT_RETENTION_DAYS")
    assert auth_events.purge(db, now) == 1


# ── last active ──

def test_any_signed_in_request_counts_as_activity_but_not_every_one_writes(client, db):
    client.get("/admin/me", headers=auth())
    first = db.get(UserModel, "u-admin").last_active_at
    assert first is not None
    client.get("/admin/me", headers=auth())
    db.expire_all()
    assert db.get(UserModel, "u-admin").last_active_at == first


def test_older_controllers_that_read_the_header_count_too(client, db):
    client.post("/foods/get_all_foods", headers=auth(ANN))
    assert db.get(UserModel, "u-ann").last_active_at is not None


def test_a_bad_token_is_nobody(client, db):
    assert client.get("/admin/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert auth_events._last_touch == {}


def test_users_list_has_dates_and_sorts_by_them(client, db):
    db.get(UserModel, "u-old").created_at = None
    db.get(UserModel, "u-ann").last_login_at = datetime(2026, 12, 2, 9)
    db.get(UserModel, "u-admin").last_login_at = datetime(2026, 12, 1, 9)
    db.commit()
    rows = client.get("/admin/users?sort=last_login_at", headers=auth()).json()
    assert [r["username"] for r in rows] == ["ann", "boss", "old"]
    assert rows[0]["last_login_at"] == "2026-12-02T09:00:00Z"
    assert rows[2]["created_at"] is None and rows[2]["last_login_at"] is None
    assert client.get("/admin/users?sort=password", headers=auth()).status_code == 422


def days(db, user_id="u-ann"):
    db.rollback()
    return db.scalars(select(UserActivityDayModel).filter_by(user_id=user_id)
                      .order_by(UserActivityDayModel.day)).all()


class _Clock(datetime):
    now_utc = datetime(2026, 12, 15, 20, 58)  # 23:58 in Nairobi

    @classmethod
    def utcnow(cls):
        return cls.now_utc


def test_each_day_of_use_is_counted_once_by_the_nairobi_day(client, db, monkeypatch):
    monkeypatch.setattr(auth_events, "datetime", _Clock)
    monkeypatch.setattr(_Clock, "now_utc", datetime(2026, 12, 15, 20, 58))
    auth_events.touch("u-ann")
    auth_events.touch("u-ann")
    # Three minutes on it is tomorrow there, though not yet by UTC, and still
    # inside the interval between writes.
    monkeypatch.setattr(_Clock, "now_utc", datetime(2026, 12, 15, 21, 1))
    auth_events.touch("u-ann")
    assert [str(d.day) for d in days(db)] == ["2026-12-15", "2026-12-16"]


def test_later_use_moves_only_the_end_of_the_day(client, db, monkeypatch):
    monkeypatch.setattr(auth_events, "datetime", _Clock)
    for hour in (6, 9):
        monkeypatch.setattr(_Clock, "now_utc", datetime(2026, 12, 15, hour))
        auth_events._last_touch.clear()
        auth_events.touch("u-ann")
    [day] = days(db)
    assert (day.first_active_at.hour, day.last_active_at.hour) == (6, 9)


def test_signing_in_counts_as_a_day_of_use(client, db):
    login(client)
    login(client)
    assert len(days(db)) == 1
    assert [e.event for e in events(db)] == ["login", "login"]


def test_a_day_already_counted_by_another_request_is_no_error(db, monkeypatch):
    now = datetime.utcnow()
    auth_events._count_day(db, "u-ann", now)
    db.commit()

    class Missed:
        rowcount = 0

    real = db.execute
    # As if the row arrived between looking for it and adding it.
    monkeypatch.setattr(db, "execute", lambda *a, **k: Missed())
    db.expunge_all()
    auth_events._count_day(db, "u-ann", now)
    monkeypatch.setattr(db, "execute", real)
    db.commit()
    assert len(days(db)) == 1


# ── removed admins ──

def test_a_removed_admin_is_out_at_once(client, db):
    ann = auth({**ANN, "role": "admin"})
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "admin"})
    assert client.get("/admin/me", headers=ann).status_code == 200
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "user"})

    # The same token, on the admin site, the app's admin routes, and the older
    # ones that read the header themselves.
    assert client.get("/admin/me", headers=ann).status_code == 403
    assert client.post("/athlete/admin/orders/queue", headers=ann).status_code == 403
    food_id = "6f1c2f5e-0000-4000-8000-000000000003"
    foods = [{"image_url": "x.png", "name": "Sneaky", "macro_nutrient": "Fat", "meal_type": "fruit",
              "reference_portion_grams": 100,
              "calories": {"id": food_id, "food_id": food_id, "total": 1, "breakdown": {}}}]
    assert client.post("/foods/bulk_add", headers=ann, json=foods).status_code == 403
    # Refused as someone who isn't an admin, not signed out: 403 throughout.


def test_a_deleted_admins_token_is_refused(client):
    ghost = auth({"user_id": "u-gone", "username": "gone", "role": "admin"})
    assert client.get("/admin/me", headers=ghost).status_code == 401


def test_an_admin_is_refused_when_the_role_cannot_be_checked(client, monkeypatch):
    def down():
        raise RuntimeError("no database")

    monkeypatch.setattr(connect, "SessionLocal", down)
    assert client.get("/admin/me", headers=auth()).status_code == 503


def test_a_new_admin_signs_in_again_for_it(client):
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "admin"})
    assert client.get("/admin/me", headers=auth(ANN)).status_code == 403


# ── suspension ──

SUSPENDED = "This account is suspended. Please contact support."


def suspend(client, user_id="u-ann", reason="Chargeback fraud"):
    return client.put(f"/admin/users/{user_id}/suspension", headers=auth(), json={"reason": reason})


def restore(client, user_id="u-ann"):
    return client.delete(f"/admin/users/{user_id}/suspension", headers=auth())


def test_a_suspended_account_is_out_at_once_and_back_when_restored(client, db):
    assert client.post("/athlete/profile/get", headers=auth(ANN)).status_code != 401
    row = suspend(client).json()
    assert row["suspended_at"].endswith("Z") and row["suspended_reason"] == "Chargeback fraud"

    reply = client.post("/athlete/profile/get", headers=auth(ANN))
    assert (reply.status_code, reply.json()["detail"]) == (401, SUSPENDED)
    # The older routes read the header themselves, and are closed too.
    db.get(UserModel, "u-ann").last_active_at = None
    db.commit()
    auth_events._last_touch.clear()
    assert client.post("/foods/get_all_foods", headers=auth(ANN)).status_code >= 400
    # Being turned away is not using the app.
    db.rollback()
    assert db.get(UserModel, "u-ann", populate_existing=True).last_active_at is None

    row = restore(client).json()
    assert (row["suspended_at"], row["suspended_reason"]) == (None, None)
    assert client.post("/athlete/profile/get", headers=auth(ANN)).status_code != 401


def test_a_suspended_account_cannot_sign_in(client, db):
    suspend(client)
    # A stranger guessing passwords learns nothing.
    assert login(client, password="nope").status_code == 401
    reply = login(client)
    assert reply.status_code == 403
    # The app shows one, the websites the other.
    assert reply.json()["message"] == reply.json()["payload"] == SUSPENDED
    assert "fraud" not in reply.text
    assert [e.reason for e in events(db)] == ["wrong_password", "suspended"]
    restore(client)
    assert login(client).status_code == 200


@pytest.mark.parametrize("linked", [True, False])
def test_a_suspended_account_cannot_come_in_through_google(client, db, monkeypatch, linked):
    if linked:
        db.get(UserModel, "u-ann").google_oauth_id = "g9"
        db.commit()
    suspend(client)
    claims = {"sub": "g9", "email": "ann@x.ke", "name": "ann"}
    monkeypatch.setattr(auth_module.helpers, "decode_google_jwt", lambda token: {"status": "success", "data": claims})
    reply = client.post("/auth/google_oauth_login", json={"token": "t"})
    assert (reply.status_code, reply.json()["payload"]) == (403, SUSPENDED)
    db.rollback()
    ann = db.get(UserModel, "u-ann", populate_existing=True)
    assert ann.google_oauth_id == ("g9" if linked else None)
    assert [(e.event, e.reason) for e in events(db)] == [("login_failed", "suspended")]


def test_resetting_the_password_does_not_lift_a_suspension(client):
    suspend(client)
    client.post("/auth/generate_otp", json={"email": "ann@x.ke"})
    client.post("/auth/reset_password", json={"email": "ann@x.ke", "new_password": "new", "otp": "123456"})
    assert login(client, password="new").status_code == 403


def test_suspending_needs_a_reason_and_someone_else(client):
    assert suspend(client, reason="   ").status_code == 422
    assert suspend(client, "u-admin").status_code == 409
    assert suspend(client, "nobody").status_code == 404
    assert restore(client, "nobody").status_code == 404
    path = "/admin/users/u-old/suspension"
    assert client.put(path, headers=auth(ANN), json={"reason": "spite"}).status_code == 403
    assert client.delete(path, headers=auth(ANN)).status_code == 403


def test_a_suspended_admin_is_out_and_still_an_admin_after(client):
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "admin"})
    ann = auth({**ANN, "role": "admin"})
    suspend(client)
    assert client.get("/admin/me", headers=ann).status_code == 401
    restore(client)
    assert client.get("/admin/me", headers=ann).status_code == 200


def test_correcting_the_reason_keeps_the_date(client):
    first = suspend(client).json()["suspended_at"]
    again = suspend(client, reason="Asked us to").json()
    assert (again["suspended_at"], again["suspended_reason"]) == (first, "Asked us to")


def test_suspending_and_restoring_are_logged_with_the_reason(client, db):
    suspend(client)
    restore(client)
    on, off = logged(db)
    assert (on.action, on.entity_type, on.entity_label) == ("update", "user", "ann")
    assert on.changes["suspended_reason"] == {"from": None, "to": "Chargeback fraud"}
    assert on.changes["suspended_at"]["from"] is None and on.changes["suspended_at"]["to"]
    assert off.changes["suspended_reason"] == {"from": "Chargeback fraud", "to": None}


def test_the_reason_leaves_with_the_account(client, db):
    suspend(client)
    restore(client)
    path = next(r.path for r in user_routes.router.routes if "delete" in r.path)
    assert client.post(path, headers=auth(ANN)).json()["status"] == "success"
    assert all(set(r.changes) == {"suspended_at"} for r in logged(db))


def test_suspended_people_get_no_pushes(db, monkeypatch):
    from controllers.helpers import notification_scheduler, push
    ann = db.get(UserModel, "u-ann")
    ann.device_token, ann.suspended_at = "phone", datetime.utcnow()
    db.commit()
    monkeypatch.setattr(push.messaging, "Message", lambda **kw: kw)
    monkeypatch.setattr(push.messaging, "Notification", lambda **kw: kw)
    assert push.send_push(db, "u-ann", "Hi", "there") is False
    monkeypatch.setattr(notification_scheduler, "SessionLocal", lambda: db)
    reply = notification_scheduler.NotificationScheduler()._send_scheduled_notification("u-ann", "lunch")
    assert reply["error"] == "Account suspended"
    db.get(UserModel, "u-ann").suspended_at = None
    db.commit()
    assert push.send_push(db, "u-ann", "Hi", "there") is True


def test_a_deleted_accounts_token_is_refused(client):
    ghost = auth({"user_id": "u-gone", "username": "gone", "role": "user"})
    assert client.post("/athlete/profile/get", headers=ghost).status_code == 401


# ── audit log ──

def test_role_change_is_logged(client, db):
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "admin"})
    [row] = logged(db)
    assert (row.actor_id, row.actor_name, row.action) == ("u-admin", "boss", "update")
    assert (row.entity_type, row.entity_id, row.entity_label) == ("user", "u-ann", "ann")
    assert row.changes == {"role": {"from": "user", "to": "admin"}}
    assert row.user_agent == AGENT and row.created_at is not None


def test_food_edit_keeps_before_and_after_in_one_row(client, db):
    client.patch("/admin/foods/oats", headers=auth(), json={
        "name": "Rolled Oats", "is_plannable": True, "calories": {"total": 380, "breakdown": {}}})
    [row] = logged(db)
    # is_plannable was sent but did not change.
    assert row.changes == {"name": {"from": "Oats", "to": "Rolled Oats"},
                           "calories_total": {"from": 100, "to": 380}}


def test_saving_without_changes_logs_nothing(client, db):
    assert client.patch("/admin/foods/oats", headers=auth(), json={"name": "Oats"}).status_code == 200
    assert logged(db) == []


def test_calories_alone_still_name_the_food(client, db):
    client.patch("/admin/foods/oats", headers=auth(), json={"calories": {"total": 5, "breakdown": {}}})
    [row] = logged(db)
    assert (row.entity_type, row.entity_label) == ("food", "Oats")


def test_recipe_change_lists_only_the_lines_that_changed(client, db):
    client.patch("/admin/blends/nguvu", headers=auth(), json={"ingredients": [
        {"ingredient_id": "oats", "grams_per_reference": 60},
        {"ingredient_id": "chia", "grams_per_reference": 20},
    ]})
    [row] = logged(db)
    assert (row.entity_type, row.action) == ("blend", "update")
    assert row.changes["ingredients"] == {
        "from": [{"ingredient_id": "milk", "name": "Milk", "grams": 240, "optional": False}],
        "to": [{"ingredient_id": "chia", "name": "Chia", "grams": 20, "optional": False}],
    }


@pytest.mark.parametrize("call", [
    lambda c: c.delete("/admin/blends/nguvu", headers=auth()),
    lambda c: c.post("/athlete/admin/blends/delete", headers=auth(), json={"blend_food_id": "nguvu"}),
])
def test_a_deleted_blend_leaves_a_full_copy(client, db, call):
    assert call(client).status_code in (200, 204)
    assert db.get(FoodModel, "nguvu", populate_existing=True) is None
    [row] = logged(db)
    assert (row.action, row.entity_type, row.entity_label) == ("delete", "blend", "Nguvu")
    assert row.changes["kit_price"] == {"from": 400.0, "to": None}
    assert row.changes["calories_total"] == {"from": 100, "to": None}
    assert [l["name"] for l in row.changes["ingredients"]["from"]] == ["Milk", "Oats"]


def test_create_is_logged(client, db):
    client.post("/admin/blends", headers=auth(), json={
        "name": "Asubuhi", "ingredients": [{"ingredient_id": "oats", "grams_per_reference": 50}]})
    [row] = logged(db)
    assert (row.action, row.entity_type, row.entity_label) == ("create", "blend", "Asubuhi")
    assert row.changes["ingredients"]["to"][0]["grams"] == 50


def test_costing_changes_are_logged(client, db):
    client.post("/admin/costing/ingredients/oats", headers=auth(), json={"cost_per_kg": 250})
    client.put("/admin/costing/settings", headers=auth(), json={"target_margin_percent": 35})
    item = client.post("/admin/costing/items", headers=auth(),
                       json={"name": "Jar", "amount": 30, "basis": "per_kit"}).json()
    client.put(f"/admin/costing/items/{item['id']}", headers=auth(),
               json={"name": "Jar", "amount": 45, "basis": "per_kit"})
    client.delete(f"/admin/costing/items/{item['id']}", headers=auth())
    price, setting, created, updated, deleted = logged(db)
    assert (price.entity_type, price.entity_label) == ("ingredient_price", "Oats")
    assert price.changes["cost_per_kg"]["to"] == 250
    assert (setting.entity_type, setting.entity_id) == ("costing_setting", "target_margin_percent")
    assert updated.changes == {"amount": {"from": 30.0, "to": 45.0}}
    assert [r.action for r in (created, updated, deleted)] == ["create", "update", "delete"]


def test_a_refused_change_logs_nothing(client, db):
    response = client.patch("/admin/blends/nguvu", headers=auth(), json={
        "name": "Renamed", "ingredients": [{"ingredient_id": "ghost", "grams_per_reference": 1}]})
    assert response.status_code == 422
    assert logged(db) == []
    # Nor does it turn up attached to the next change.
    client.patch("/admin/foods/oats", headers=auth(), json={"name": "Oat"})
    assert [r.entity_id for r in logged(db)] == ["oats"]


def test_rollback_drops_what_was_noted(db):
    from utils import request_context
    token = request_context._current.set(request_context.RequestContext(claims=ADMIN))
    try:
        db.get(FoodModel, "oats").name = "X"
        db.flush()
        db.rollback()
        db.add(CostItemModel(name="Jar", amount=1, basis="per_kit"))
        db.commit()
    finally:
        request_context._current.reset(token)
    assert [r.entity_type for r in logged(db)] == ["cost_item"]


def test_a_change_through_the_apps_older_route_is_logged(client, db):
    uji = "6f1c2f5e-0000-4000-8000-000000000001"
    db.add(food(uji, "Uji"))
    db.commit()
    response = client.post("/foods/edit_food", headers=auth(), json={
        "id": uji, "name": "Uji Mix", "image_url": "u.png", "macro_nutrient": "Carbohydrate",
        "meal_type": "breakfast or snack"})
    assert response.status_code == 200
    [row] = logged(db)
    assert row.changes == {"name": {"from": "Uji", "to": "Uji Mix"}, "image_url": {"from": None, "to": "u.png"}}


@pytest.mark.parametrize("path,body", [
    ("/foods/edit_food", {"name": "X", "image_url": "x", "macro_nutrient": "Fat", "meal_type": "fruit"}),
    ("/foods/delete_food", {}),
    ("/calories/update_calorie_info", {"total": 1, "breakdown": {}}),
])
def test_only_admins_change_the_library(client, db, path, body):
    id = "6f1c2f5e-0000-4000-8000-000000000002"
    db.add(food(id, "Mukimo"))
    db.commit()
    db.get(FoodModel, id).calories.id = id
    db.commit()
    assert client.post(path, json={"id": id, **body}).status_code == 401
    assert client.post(path, headers=auth(ANN), json={"id": id, **body}).status_code == 403
    db.rollback()
    kept = db.get(FoodModel, id, populate_existing=True)
    assert (kept.name, kept.calories.total) == ("Mukimo", 100)
    assert logged(db) == []


def test_a_catalogue_change_is_logged_whoever_makes_it(db):
    from utils import request_context
    token = request_context._current.set(request_context.RequestContext(claims=ANN))
    try:
        db.get(FoodModel, "oats").name = "Changed by ann"
        db.commit()
    finally:
        request_context._current.reset(token)
    [row] = logged(db)
    assert (row.actor_name, row.actor_role) == ("ann", "user")


def test_customers_orders_and_accounts_are_not_administration(client, db):
    from utils import request_context
    order = BlendOrderModel(id="o1", user_id="u-ann", blend_food_id="nguvu", blend_name="Nguvu", amount=400,
                            status=BlendOrderStatus.AWAITING_PAYMENT, contact_phone="0700")
    for name, column in BlendOrderModel.__table__.columns.items():
        key = BlendOrderModel.__mapper__.get_property_by_column(column).key
        if not column.nullable and getattr(order, key) is None and column.default is None and not column.server_default:
            kind = column.type.python_type
            setattr(order, key, datetime.utcnow() if kind is datetime else {} if kind is dict else kind())
    token = request_context._current.set(request_context.RequestContext(claims=ANN))
    try:
        db.add(order)
        db.commit()
        order.status = BlendOrderStatus.CONFIRMED
        db.commit()
        assert logged(db) == []
        request_context.current().claims = ADMIN
        order.status = BlendOrderStatus.OUT_FOR_DELIVERY
        db.commit()
    finally:
        request_context._current.reset(token)
    [row] = logged(db)
    assert row.entity_type == "blend_order"
    assert row.changes["status"] == {"from": BlendOrderStatus.CONFIRMED.value,
                                     "to": BlendOrderStatus.OUT_FOR_DELIVERY.value}


def test_the_old_value_is_known_even_when_it_was_not_loaded(db):
    from utils import request_context
    oats = db.get(FoodModel, "oats")
    line = db.scalar(select(FoodIngredientModel).where(FoodIngredientModel.ingredient_id == "oats"))
    db.commit()  # drops what both had loaded
    token = request_context._current.set(request_context.RequestContext(claims=ADMIN))
    try:
        oats.name, oats.is_perishable = "Shayiri", False
        line.grams_per_reference = 75
        db.commit()
    finally:
        request_context._current.reset(token)
    rows = {r.entity_id: r.changes for r in logged(db)}
    assert rows["oats"] == {"name": {"from": "Oats", "to": "Shayiri"}}
    assert [rows["nguvu"]["ingredients"][side][0]["grams"] for side in ("from", "to")] == [60, 75]


def test_scripts_write_nothing(db):
    db.get(FoodModel, "oats").name = "Seeded"
    db.commit()
    assert logged(db) == []


def test_opening_a_profile_is_logged_but_listing_is_not(client, db):
    client.get("/admin/users", headers=auth())
    client.get("/admin/users/u-ann", headers=auth())
    assert [(r.action, r.entity_id) for r in logged(db)] == [("view", "u-ann")]


def test_deleting_an_account_clears_its_details_but_keeps_the_record(client, db):
    client.patch("/admin/users/u-ann/role", headers=auth(), json={"role": "admin"})
    client.post("/admin/costing/items", headers=auth({**ANN, "role": "admin"}),
                json={"name": "Jar", "amount": 30, "basis": "per_kit"})
    path = next(r.path for r in user_routes.router.routes if "delete" in r.path)
    assert client.post(path, headers=auth(ANN)).json()["status"] == "success"
    role, item = logged(db)
    assert (role.entity_id, role.entity_label, role.actor_name) == ("u-ann", None, "boss")
    assert (item.actor_id, item.actor_name, item.ip_address) == ("u-ann", None, None)
    [gone] = events(db, event="account_deleted")
    assert (gone.user_id, gone.ip_address) == (None, None)


# ── reading it back ──

def test_audit_log_filters_and_pages(client, db):
    for name in ("A", "B", "C"):
        client.patch("/admin/foods/oats", headers=auth(), json={"name": f"Oats {name}"})
    client.patch("/admin/foods/milk", headers=auth(), json={"name": "Maziwa"})

    page = client.get("/admin/audit-log?entity_type=food&entity_id=oats&limit=2", headers=auth()).json()
    assert page["total"] == 3
    assert [r["entity_label"] for r in page["items"]] == ["Oats C", "Oats B"]
    assert page["items"][0]["created_at"].endswith("Z")
    get = lambda query: client.get(f"/admin/audit-log?{query}", headers=auth()).json()["total"]  # noqa: E731
    assert get("search=maz") == 1
    assert get("actor_id=u-ann") == 0
    assert get("since=2100-01-01T00:00:00Z") == 0
    # A time with an offset is understood as that moment.
    assert get("until=2100-01-01T00:00:00%2B03:00") == 4


def test_auth_events_for_one_user(client, db):
    login(client)
    login(client, password="nope")
    login(client, "boss", "secret1")
    page = client.get("/admin/auth-events?user_id=u-ann", headers=auth()).json()
    assert [(r["event"], r["username"]) for r in page["items"]] == [("login_failed", "ann"), ("login", "ann")]
    assert client.get("/admin/auth-events?event=login", headers=auth()).json()["total"] == 2


def test_export_is_safe_to_open_and_is_itself_logged(client, db):
    client.patch("/admin/foods/oats", headers=auth(), json={"name": "=HYPERLINK(1)"})
    response = client.get("/admin/audit-log/export?entity_type=food", headers=auth())
    assert response.headers["content-type"].startswith("text/csv")
    [row] = csv.DictReader(io.StringIO(response.text))
    assert row["entity_label"] == "'=HYPERLINK(1)"
    assert logged(db, action="export")[0].changes == {"entity_type": "food", "rows": 1}


def test_export_refuses_rather_than_cutting_the_log_short(client, db, monkeypatch):
    from controllers import admin_activity_controller
    monkeypatch.setattr(admin_activity_controller, "EXPORT_LIMIT", 0)
    client.patch("/admin/foods/oats", headers=auth(), json={"name": "O"})
    assert client.get("/admin/audit-log/export", headers=auth()).status_code == 422


@pytest.mark.parametrize("path", ["auth-events", "audit-log", "audit-log/export"])
def test_only_admins_can_read_it(client, path):
    assert client.get(f"/admin/{path}").status_code == 401
    assert client.get(f"/admin/{path}", headers=auth(ANN)).status_code == 403


def test_the_app_itself_has_the_tracking_switched_on():
    import main
    assert any(m.cls is RequestContextMiddleware for m in main.app.user_middleware)
    assert main.audit is audit
