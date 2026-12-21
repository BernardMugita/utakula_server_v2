"""The admin site's view of who uses Utakula and who comes back."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models  # noqa: F401  registers every model
from controllers.admin_usage_controller import COHORTS, WEEKS_FOLLOWED, AdminUsageController
from models.models import Base
from models.user_activity_day_model import UserActivityDayModel
from models.user_model import UserModel

NOW = datetime(2026, 12, 17, 9)  # noon on a Thursday in Nairobi
TODAY = date(2026, 12, 17)
LONG_AGO = datetime(2025, 1, 1)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool)

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    with sessionmaker(bind=engine)() as session:
        yield session


def user(db, name, *ago, joined=LONG_AGO, role="user"):
    """Someone active the given numbers of days ago."""
    db.add(UserModel(id=name, username=name, email=f"{name}@x.ke", role=role, created_at=joined))
    db.flush()
    for days in ago:
        day = TODAY - timedelta(days=days)
        at = datetime.combine(day, datetime.min.time())
        db.add(UserActivityDayModel(user_id=name, day=day, first_active_at=at, last_active_at=at))
    db.commit()


def report(db, days=30):
    return AdminUsageController().summary(db, days, NOW)


def cohort(summary, monday):
    return next(c for c in summary.cohorts if c.week_start == monday)


def test_each_person_counts_once_in_each_window(db):
    user(db, "early", 80)  # recording had begun
    user(db, "ann", 0, 1, 2, 6)
    user(db, "ben", 0)
    user(db, "cat", 7, 10)
    user(db, "dan", 40)
    r = report(db)
    assert r.today.model_dump() == {"people": 2, "previous": 1, "complete": True}
    assert r.last_7.model_dump() == {"people": 2, "previous": 1, "complete": True}
    assert r.last_30.model_dump() == {"people": 3, "previous": 1, "complete": True}
    assert r.total_users == 5


def test_the_rolling_counts_match_counting_by_hand(db):
    seen = {"a": (0, 3, 9, 10, 33, 34), "b": (6, 7, 20, 50), "c": (29, 30, 58), "d": (1, 2, 3, 4, 5, 89)}
    for name, ago in seen.items():
        user(db, name, *ago)
    for i, row in enumerate(reversed(report(db, 45).by_day)):
        for width, got in ((1, row.active), (7, row.active_7), (30, row.active_30)):
            by_hand = sum(any(i <= a < i + width for a in ago) for ago in seen.values())
            assert got == by_hand, (row.day, width)


def test_what_was_not_recorded_is_unknown_rather_than_zero(db):
    user(db, "ann", 8)
    r = report(db)
    assert r.recorded_from == TODAY - timedelta(days=8)
    by_day = {(TODAY - row.day).days: row for row in r.by_day}
    assert (by_day[9].active, by_day[8].active, by_day[7].active) == (None, 1, 0)
    assert (by_day[3].active_7, by_day[2].active_7) == (None, 1)
    # A partial count is still shown for now, and marked as one.
    assert r.last_7.model_dump() == {"people": 0, "previous": None, "complete": True}
    assert r.last_30.model_dump() == {"people": 1, "previous": None, "complete": False}


def test_nobody_yet(db):
    r = report(db)
    assert (r.recorded_from, r.total_users, r.signups) == (None, 0, 0)
    assert r.today.model_dump() == {"people": 0, "previous": None, "complete": False}
    assert len(r.by_day) == 30 and len(r.cohorts) == COHORTS


def test_admins_are_left_out(db):
    user(db, "boss", 0, 30, role="admin", joined=NOW)
    user(db, "ann", 0)
    r = report(db)
    assert (r.today.people, r.total_users, r.signups) == (1, 1, 0)
    # Though an admin's use does show that recording had begun.
    assert r.recorded_from == TODAY - timedelta(days=30)


def test_signups_fall_on_nairobi_days(db):
    user(db, "late", joined=datetime(2026, 12, 10, 21))  # midnight on the 11th in Nairobi
    user(db, "before", joined=datetime(2026, 12, 10, 20, 59))
    r = report(db, 7)
    assert (r.by_day[0].day, r.by_day[0].signups, r.signups) == (date(2026, 12, 11), 1, 1)


def test_signups_before_dates_were_kept_are_unknown(db):
    user(db, "ann", joined=NOW - timedelta(days=2))
    assert report(db, 5).by_day[0].signups == 0  # every account has a date, so nobody joined
    user(db, "old")
    db.query(UserModel).filter_by(id="old").update({"created_at": None})
    db.commit()
    assert [row.signups for row in report(db, 5).by_day] == [None, None, 1, 0, 0]


def test_coming_back_is_counted_from_each_persons_own_signup(db):
    monday = date(2026, 11, 16)
    ago = (TODAY - monday).days
    user(db, "recorder", 89)
    # Joined on the Monday: back on day 7, the first of the second week.
    user(db, "mon", ago, ago - 7, joined=datetime(2026, 11, 16, 9))
    # Joined on the Sunday: next day is still the first week, day 14 is the third.
    user(db, "sun", ago - 6, ago - 7, ago - 20, joined=datetime(2026, 11, 22, 9))
    user(db, "gone", joined=datetime(2026, 11, 18, 9))
    c = cohort(report(db), monday)
    assert c.signups == 3
    assert c.came_back[:2] == [1, 1]
    assert len(c.came_back) == WEEKS_FOLLOWED


def test_a_week_is_shown_only_once_it_is_over_for_everyone(db):
    user(db, "recorder", 89)
    # Whoever joined on Sunday the 29th ends their second week on 12 December
    # and their third on the 19th, two days from now.
    assert cohort(report(db), date(2026, 11, 23)).came_back[:2] == [0, None]
    assert cohort(report(db), date(2026, 12, 7)).came_back == [None] * WEEKS_FOLLOWED


def test_weeks_before_recording_are_not_taken_for_people_leaving(db):
    user(db, "ann", 24, joined=datetime(2026, 11, 2, 9))  # first record: 23 Nov
    c = cohort(report(db), date(2026, 11, 2))
    assert c.came_back[:4] == [None, None, 1, 0]


def test_only_admins_can_see_it():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes import admin_routes
    from utils.jwt_utils import create_access_token

    app = FastAPI()
    app.include_router(admin_routes.router)
    client = TestClient(app)
    token = create_access_token({"user_id": "ann", "username": "ann", "role": "user"})
    assert client.get("/admin/usage").status_code == 401
    assert client.get("/admin/usage", headers={"Authorization": f"Bearer {token}"}).status_code == 403
