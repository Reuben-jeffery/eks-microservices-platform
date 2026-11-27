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


# ------------------------------------------------------------------ TLS + Secrets Manager


def test_ssl_mode_reaches_the_engine(monkeypatch) -> None:
    from app import db
    from app.connections import db_connect_args

    captured = {}
    monkeypatch.setattr(db, "create_async_engine", lambda url, **kw: captured.update(kw))

    db.make_engine(Settings(database_url="postgresql+asyncpg://u:p@h/payments", db_ssl_mode="require"))
    assert captured["connect_args"] == db_connect_args("require") == {"ssl": "require"}

    db.make_engine(Settings(database_url="postgresql+asyncpg://u:p@h/payments"))
    assert captured["connect_args"] == {}  # default: plain (Compose / kind)


def test_database_credentials_from_secret() -> None:
    from app.main import resolve_connection_settings

    cfg = Settings(database_url="postgresql+asyncpg://placeholder@db:5432/payments", database_secret_arn="arn:rds")
    out = resolve_connection_settings(cfg, fetch=lambda arn: {"username": "platform_admin", "password": "p@ss"})

    assert out.database_url == "postgresql+asyncpg://platform_admin:p%40ss@db:5432/payments"


def test_no_secret_arn_means_no_aws_call() -> None:
    from app.main import resolve_connection_settings

    cfg = Settings(database_url="postgresql+asyncpg://u:p@db/payments")
    assert resolve_connection_settings(cfg, fetch=lambda arn: pytest.fail("fetched")) is cfg
