"""Counting requests, telling faults from refusals, and what the admin sees."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from controllers.admin_health_controller import AdminHealthController
from controllers.helpers import admin_alerts, api_health
from models.api_health_model import ApiErrorModel, ApiStatModel
from models.models import Base

NOW = datetime(2026, 12, 21, 9, 25)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    with sessionmaker(bind=engine, autoflush=False)() as session:
        yield session


@pytest.fixture(autouse=True)
def nothing_counted():
    api_health._stats.clear()
    api_health._errors.clear()
    yield
    api_health._stats.clear()
    api_health._errors.clear()


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(api_health.ApiHealthMiddleware)

    @app.get("/things/{thing}")
    def thing(thing: int):
        return thing

    @app.get("/health")
    def health():
        return "ok"

    @app.get("/crash")
    def crash():
        raise KeyError("role")

    @app.get("/wrapped/{status}")
    def wrapped(status: int):
        # As the older controllers do.
        try:
            raise HTTPException(status, "no")
        except Exception as e:
            return JSONResponse(status_code=500, content={"status": "error", "message": "Error", "payload": str(e)})

    return TestClient(app, raise_server_exceptions=False)


def saved(db):
    api_health.flush(db)
    return {r.route: r for r in db.scalars(select(ApiStatModel))}


def fill(route, n, status=200, minutes=1, ms=20, message=None):
    for _ in range(n):
        api_health.note("GET", route, status, ms, message, NOW - timedelta(minutes=minutes))


# ── counting ──

def test_requests_are_grouped_by_route_and_not_by_address(client, db):
    client.get("/things/1")
    client.get("/things/2")
    client.get("/things/x")
    client.get("/secret-token-123")
    client.get("/health")
    rows = saved(db)
    assert set(rows) == {"/things/{thing}", api_health.NO_ROUTE}
    assert (rows["/things/{thing}"].requests, rows["/things/{thing}"].refused) == (3, 1)
    assert rows["/things/{thing}"].errors == 0


def test_a_crash_is_an_error_and_says_what_it_was(client, db):
    assert client.get("/crash").status_code == 500
    assert saved(db)["/crash"].errors == 1
    (error,) = db.scalars(select(ApiErrorModel)).all()
    assert (error.status, error.message) == (500, "KeyError: 'role'")


def test_a_refusal_wrapped_in_a_500_is_not_the_servers_fault(client, db):
    client.get("/wrapped/401")
    client.get("/wrapped/503")
    row = saved(db)["/wrapped/{status}"]
    assert (row.requests, row.errors, row.refused) == (2, 1, 1)
    assert api_health._WRAPPED_REFUSAL.search("Error deleting food: 404: food not found")


def test_the_reply_still_reaches_the_caller_whole(client):
    assert client.get("/wrapped/503").json()["payload"] == "503: no"


@pytest.mark.parametrize("raw, kept", [
    ("(IntegrityError) (1062, \"Duplicate entry 'ann@x.ke' for key 'users.email'\") [SQL: INSERT x] [parameters: {'p': 's3'}]",
     "(IntegrityError) (1062, \"Duplicate entry for key 'users.email'\")"),
    ("No account for ann@x.ke on 254712345678", "No account for [email] on [number]"),
    ("bad [type=int, input_value='my secret', input_type=str]", "bad [type=int, input_type=str]"),
    ("", None),
])
def test_personal_details_are_left_out(raw, kept):
    assert api_health.clean(raw) == kept


def test_counts_add_up_across_saves(db):
    fill("/a", 2, ms=100)
    api_health.flush(db)
    fill("/a", 1, ms=2500)
    api_health.flush(db)
    api_health.flush(db)
    (row,) = db.scalars(select(ApiStatModel)).all()
    assert (row.requests, row.slow, row.total_ms, row.max_ms) == (3, 1, 2700, 2500)
    assert row.starts_at == datetime(2026, 12, 21, 9, 20)


def test_nothing_is_lost_while_the_database_is_down(db, monkeypatch):
    fill("/a", 2, 500, message="boom")

    def down():
        raise RuntimeError("gone")

    with monkeypatch.context() as m:
        m.setattr(db, "commit", down)
        with pytest.raises(RuntimeError):
            api_health.flush(db)
    fill("/a", 1)
    assert saved(db)["/a"].requests == 3
    assert len(db.scalars(select(ApiErrorModel)).all()) == 2


def test_old_counts_are_removed(db):
    fill("/a", 1, 500)
    api_health.flush(db)
    assert api_health.purge(db, NOW + timedelta(days=30)) == 0
    assert api_health.purge(db, NOW + timedelta(days=32)) == 2


# ── the page ──

def test_the_last_day_goes_by_the_hour(db):
    fill("/a", 3)
    fill("/a", 1, 500, minutes=61, message="boom")
    fill("/b", 1, 404, minutes=60 * 24)  # a minute too old for the first hour shown
    fill("/slow", 1, ms=4000)
    api_health.flush(db)
    r = AdminHealthController().summary(db, "day", NOW)
    assert len(r.points) == 24
    assert r.points[-1].start.replace(tzinfo=None) == datetime(2026, 12, 21, 9)
    assert [p.requests for p in r.points[-2:]] == [1, 4]
    assert (r.totals.requests, r.totals.errors, r.totals.slow, r.totals.max_ms) == (5, 1, 1, 4000)
    assert [x.route for x in r.routes] == ["/a", "/slow"]
    assert [e.message for e in r.errors] == ["boom"]


def test_longer_periods_go_by_nairobi_days(db):
    api_health.note("GET", "/a", 200, 5, at=datetime(2026, 12, 20, 21))  # midnight on the 21st there
    api_health.note("GET", "/a", 200, 5, at=datetime(2026, 12, 20, 20, 59))
    api_health.flush(db)
    r = AdminHealthController().summary(db, "week", NOW)
    assert [p.requests for p in r.points] == [0, 0, 0, 0, 0, 1, 1]
    assert [p.recorded for p in r.points] == [False] * 5 + [True, True]
    assert len(AdminHealthController().summary(db, "month", NOW).points) == 30


def test_nothing_counted_yet(db):
    r = AdminHealthController().summary(db, "day", NOW)
    assert (r.recorded_since, r.totals.requests, r.routes, r.errors) == (None, 0, [], [])


def test_only_admins_can_see_it():
    from routes import admin_routes
    from utils.jwt_utils import create_access_token

    app = FastAPI()
    app.include_router(admin_routes.router)
    token = create_access_token({"user_id": "ann", "username": "ann", "role": "user"})
    client = TestClient(app)
    assert client.get("/admin/api-health").status_code == 401
    assert client.get("/admin/api-health", headers={"Authorization": f"Bearer {token}"}).status_code == 403


# ── the alert ──

def alerted(db):
    api_health.flush(db)
    return admin_alerts.sweep(db, NOW)


def test_one_route_failing_every_time_is_an_alert(db):
    fill("/fine", 500)
    fill("/broken", 5, 500, message="boom")
    (alert,) = alerted(db)
    assert (alert.kind, alert.severity, alert.times) == ("api_errors", "urgent", 5)
    assert "GET /broken (5)" in alert.body and "5 of about 505" in alert.body


def test_errors_spread_over_many_routes_are_an_alert(db):
    for i in range(10):
        fill(f"/r{i}", 5)
        fill(f"/r{i}", 1, 500)
    assert len(alerted(db)) == 1


def test_a_few_errors_in_plenty_of_traffic_are_not(db):
    fill("/a", 500)
    fill("/a", 9, 500)
    assert alerted(db) == []


def test_expired_logins_are_not_an_alert(db):
    fill("/a", 50, 500, message="401: Token has expired")
    assert alerted(db) == []
