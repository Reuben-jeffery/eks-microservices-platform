import uuid

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_healthz(client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_ok(client) -> None:
    resp = client.get("/readyz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "checks": {"database": "ok", "queue": "ok", "event_bus": "ok"}}


def test_readyz_503_when_database_down(client, monkeypatch) -> None:
    class UnreachableEngine:
        def connect(self):
            raise OSError("database unavailable")

    monkeypatch.setattr(client.app.state, "engine", UnreachableEngine())

    resp = client.get("/readyz")

    assert resp.status_code == 503
    assert resp.json()["checks"]["database"] == "error: OSError"


def test_readyz_503_when_event_bus_missing(client, aws) -> None:
    aws.events.delete_event_bus(Name="orders-bus")

    resp = client.get("/readyz")

    assert resp.status_code == 503
    assert resp.json()["checks"]["event_bus"].startswith("error:")


def test_get_payment_404(client) -> None:
    assert client.get(f"/payments/{uuid.uuid4()}").status_code == 404


def test_settings_from_env(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db/payments")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://localstack:4566")
    monkeypatch.setenv("PAYMENT_SUCCESS_RATE", "0.75")

    s = Settings()

    assert s.aws_endpoint_url == "http://localstack:4566"
    assert s.payment_success_rate == 0.75
    assert s.payments_queue_name == "payments-q" and s.event_bus_name == "orders-bus"


def test_settings_reject_invalid_success_rate(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite://")
    monkeypatch.setenv("PAYMENT_SUCCESS_RATE", "1.5")

    with pytest.raises(ValidationError):
        Settings()


def test_create_schema_takes_advisory_lock_on_postgres_only() -> None:
    """Replicas starting together must not race on CREATE TYPE (seen on kind)."""
    import asyncio

    from app import db

    executed: list[str] = []

    class Conn:
        def __init__(self, dialect: str) -> None:
            self.dialect = type("D", (), {"name": dialect})()

        async def execute(self, stmt, params=None):
            executed.append(f"{stmt} {params}")

        async def run_sync(self, fn):
            executed.append("create_all")

    class Begin:
        def __init__(self, dialect: str) -> None:
            self.conn = Conn(dialect)

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, *exc):
            return False

    class Engine:
        def __init__(self, dialect: str) -> None:
            self.dialect = dialect

        def begin(self):
            return Begin(self.dialect)

    asyncio.run(db.create_schema(Engine("postgresql")))
    assert executed == [f"SELECT pg_advisory_xact_lock(:key) {{'key': {db.SCHEMA_LOCK_KEY}}}", "create_all"]

    executed.clear()
    asyncio.run(db.create_schema(Engine("sqlite")))
    assert executed == ["create_all"]
