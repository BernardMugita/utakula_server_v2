import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.models import Base
from models.user_model import UserModel
from routes import stats_routes


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MealPlanModel.__table__,
        MealPlanDayModel.__table__, MealPlanMealModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db):
    stats_routes.clear_cache()
    app = FastAPI()
    app.include_router(stats_routes.router)
    app.dependency_overrides[stats_routes.get_db_connection] = lambda: db
    yield TestClient(app)
    stats_routes.clear_cache()


def seed(db):
    db.add_all([
        UserModel(id="u1", username="ann", email="ann@x.ke", device_token="tok-a"),
        UserModel(id="u2", username="ben", email="ben@x.ke", device_token="tok-a"),
        UserModel(id="u3", username="cat", email="cat@x.ke", device_token="tok-c"),
        UserModel(id="u4", username="dan", email="dan@x.ke"),
        UserModel(id="u5", username="eve", email="eve@x.ke", device_token=""),
    ])
    db.add(MealPlanModel(id="p1", user_id="u1", members=[], meal_plan={}))
    db.add(MealPlanDayModel(id="d1", meal_plan_id="p1", day="Monday"))
    db.add(MealPlanDayModel(id="d2", meal_plan_id="p1", day="Tuesday"))
    for day in ("d1", "d2"):
        for meal in ("breakfast", "lunch", "supper"):
            db.add(MealPlanMealModel(day_plan_id=day, meal_type=meal))
    db.commit()


def test_counts_users_devices_and_planned_meals(client, db):
    seed(db)
    response = client.get("/stats/public")
    assert response.status_code == 200
    # Shared and blank device tokens count once and not at all.
    assert response.json() == {"users": 5, "downloads": 2, "meals_planned": 6}


def test_empty_database_reports_zeros(client):
    assert client.get("/stats/public").json() == {
        "users": 0, "downloads": 0, "meals_planned": 0,
    }


def test_result_is_cached_and_cacheable(client, db):
    first = client.get("/stats/public")
    seed(db)
    second = client.get("/stats/public")
    assert second.json() == first.json()
    assert "max-age" in second.headers["cache-control"]


def test_needs_no_authentication(client):
    assert client.get("/stats/public").status_code == 200
