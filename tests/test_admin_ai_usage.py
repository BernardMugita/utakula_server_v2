"""The admin site's view of how much the assistant is used."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from controllers.admin_ai_controller import TOP_USERS, AdminAiController
from models.ai_usage_model import AiUsageModel
from models.models import Base
from models.user_model import UserModel

NOW = datetime(2026, 12, 17, 9)  # noon in Nairobi
BIG, SMALL = "openai/gpt-oss-120b", "openai/gpt-oss-20b"


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    with sessionmaker(bind=engine)() as session:
        session.add_all([UserModel(id=u, username=u, email=f"{u}@x.ke") for u in ("ann", "ben")])
        session.commit()
        yield session


def turn(db, user, at, model=BIG, prompt=100, completion=10, **kw):
    db.add(AiUsageModel(user_id=user, model=model, created_at=at, prompt_tokens=prompt,
                        completion_tokens=completion, requests=kw.pop("requests", 1), **kw))
    db.commit()


def test_everything_is_summed_once_for_each_grouping(db):
    turn(db, "ann", NOW, requests=2, recipe_requests=1, actions=3)
    turn(db, "ann", NOW - timedelta(days=1), ok=False)
    turn(db, "ben", NOW, model=SMALL, prompt=1000)
    report = AdminAiController().summary(db, 30, NOW)

    assert report.users == 2
    assert report.totals.model_dump() == {
        "turns": 3, "prompt_tokens": 1200, "completion_tokens": 30, "requests": 4,
        "recipes": 1, "actions": 3, "failed": 1}
    for rows in (report.by_day, report.by_model, report.top_users):
        assert sum(r.turns for r in rows) == 3
        assert sum(r.prompt_tokens for r in rows) == 1200
    today = report.by_day[-1]
    assert (str(today.day), today.turns, today.users) == ("2026-12-17", 2, 2)
    # Heaviest first.
    assert [(u.username, u.turns) for u in report.top_users] == [("ben", 1), ("ann", 2)]
    assert report.top_users[1].last_used_at.replace(tzinfo=None) == NOW
    assert [m.name for m in report.by_model] == ["GPT-OSS 20B", "GPT-OSS 120B"]


def test_days_are_nairobi_days_and_the_window_starts_at_midnight_there(db):
    start = datetime(2026, 12, 10, 21)  # midnight on the 11th in Nairobi
    turn(db, "ann", start - timedelta(seconds=1))
    turn(db, "ann", start)
    report = AdminAiController().summary(db, 7, NOW)
    assert len(report.by_day) == 7
    assert (str(report.by_day[0].day), report.by_day[0].turns) == ("2026-12-11", 1)
    assert report.totals.turns == 1
    # Older than the window, but it is when recording began.
    assert report.recorded_since.replace(tzinfo=None) == start - timedelta(seconds=1)


def test_nothing_used_yet(db):
    report = AdminAiController().summary(db, 30, NOW)
    assert (report.users, report.recorded_since, report.top_users) == (0, None, [])
    assert len(report.by_day) == 30


def test_the_list_of_people_is_cut_but_the_count_is_not(db):
    for i in range(TOP_USERS + 3):
        db.add(UserModel(id=f"u{i}", username=f"u{i}", email=f"u{i}@x.ke"))
        turn(db, f"u{i}", NOW)
    report = AdminAiController().summary(db, 30, NOW)
    assert (len(report.top_users), report.users) == (TOP_USERS, TOP_USERS + 3)


def test_only_admins_can_see_it():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes import admin_routes
    from utils.jwt_utils import create_access_token

    app = FastAPI()
    app.include_router(admin_routes.router)
    client = TestClient(app)
    token = create_access_token({"user_id": "ann", "username": "ann", "role": "user"})
    assert client.get("/admin/ai-usage").status_code == 401
    assert client.get("/admin/ai-usage", headers={"Authorization": f"Bearer {token}"}).status_code == 403
