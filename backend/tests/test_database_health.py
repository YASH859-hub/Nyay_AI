from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.api import health
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.database import health as database_health
from backend.app.main import app


def test_database_health_success(monkeypatch):
    monkeypatch.setattr(health, "check_database_connection", lambda: None)
    response = TestClient(app).get("/api/v1/health/database")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "connected"}


def test_database_health_failure_is_safe(monkeypatch):
    secret = "do-not-return-this"

    def fail():
        raise DatabaseNotConfiguredError(f"unavailable {secret}")

    monkeypatch.setattr(health, "check_database_connection", fail)
    response = TestClient(app).get("/api/v1/health/database")
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "unavailable"}
    assert secret not in response.text


def test_database_health_handles_sqlalchemy_errors(monkeypatch):
    def fail():
        raise OperationalError("connection", {}, Exception("synthetic"))

    monkeypatch.setattr(health, "check_database_connection", fail)
    response = TestClient(app).get("/api/v1/health/database")
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "unavailable"}


def test_connection_health_probe_executes_select_one(monkeypatch):
    class Result:
        def scalar_one(self):
            return 1

    class FakeConnection:
        statement = None

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, statement):
            self.statement = statement
            return Result()

    class FakeEngine:
        def __init__(self):
            self.connection = FakeConnection()

        def connect(self):
            return self.connection

    engine = FakeEngine()
    monkeypatch.setattr(database_health, "get_engine", lambda settings=None: engine)
    database_health.check_database_connection()
    assert str(engine.connection.statement) == "SELECT 1"
