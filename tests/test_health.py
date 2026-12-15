from fastapi import FastAPI
from fastapi.testclient import TestClient

import connect
from routes.health_routes import router


def client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_health_is_ok_when_the_database_answers(monkeypatch):
    monkeypatch.setattr(connect, "check_connection", lambda: True)
    response = client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_is_unavailable_when_the_database_does_not(monkeypatch):
    monkeypatch.setattr(connect, "check_connection", lambda: False)
    response = client().get("/health")
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


def test_check_connection_reports_a_working_database():
    # conftest points DATABASE_URL at in-memory SQLite.
    assert connect.check_connection() is True
