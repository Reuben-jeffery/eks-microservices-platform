import ssl

import pytest
from fastapi.testclient import TestClient
from redis.asyncio.connection import Connection, SSLConnection

import app.db as db_mod
from app.config import Settings
from app.connections import db_connect_args, redis_url_with, with_db_credentials
from app.main import create_app, default_redis_factory, resolve_connection_settings

PG = "postgresql+asyncpg://placeholder@db.internal:5432/orders"


# ------------------------------------------------------------------ Postgres TLS


def test_ssl_disabled_by_default() -> None:
    assert Settings(database_url=PG, redis_url="redis://r:6379/0").db_ssl_mode == "disable"
    assert db_connect_args("disable") == {}


def test_ssl_require_maps_to_asyncpg_require() -> None:
    assert db_connect_args("require") == {"ssl": "require"}


def test_ssl_verify_full_builds_verifying_context() -> None:
    ctx = db_connect_args("verify-full")["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_invalid_ssl_mode_rejected() -> None:
    with pytest.raises(ValueError):
        db_connect_args("prefer")
    with pytest.raises(ValueError):
        Settings(database_url=PG, redis_url="redis://r:6379/0", db_ssl_mode="prefer")


@pytest.mark.parametrize("mode", ["disable", "require"])
def test_engine_gets_ssl_connect_args(monkeypatch, mode) -> None:
    captured = {}
    monkeypatch.setattr(db_mod, "create_async_engine", lambda url, **kw: captured.update(kw))

    db_mod.make_engine(Settings(database_url=PG, redis_url="redis://r:6379/0", db_ssl_mode=mode))

    assert captured["connect_args"] == db_connect_args(mode)


# ------------------------------------------------------------------ credentials


def test_db_credentials_are_quoted() -> None:
    url = with_db_credentials(PG, "platform_admin", "p@ss/w:rd?")
    assert url == "postgresql+asyncpg://platform_admin:p%40ss%2Fw%3Ard%3F@db.internal:5432/orders"


@pytest.mark.parametrize(
    ("url", "tls", "password", "expected"),
    [
        ("redis://r:6379/0", False, None, "redis://r:6379/0"),  # local: unchanged
        ("redis://r:6379/0", True, None, "rediss://r:6379/0"),  # REDIS_TLS=true
        ("rediss://r:6379/0", False, None, "rediss://r:6379/0"),  # already TLS
        ("rediss://r:6379/0", True, "tok/en", "rediss://:tok%2Fen@r:6379/0"),
        ("redis://:old@r:6379/1", True, "new", "rediss://:new@r:6379/1"),  # replaces old password
    ],
)
def test_redis_url_with(url, tls, password, expected) -> None:
    assert redis_url_with(url, tls=tls, password=password) == expected


def test_resolve_fills_both_secrets() -> None:
    secrets = {
        "arn:db": {"username": "platform_admin", "password": "dbpw"},
        "arn:redis": {"auth_token": "tok"},
    }
    calls = []

    def fetch(arn):
        calls.append(arn)
        return secrets[arn]

    cfg = Settings(
        database_url=PG, redis_url="redis://master.cache.internal:6379/0",
        database_secret_arn="arn:db", redis_tls=True, redis_auth_secret_arn="arn:redis",
    )
    out = resolve_connection_settings(cfg, fetch)

    assert out.database_url == "postgresql+asyncpg://platform_admin:dbpw@db.internal:5432/orders"
    assert out.redis_url == "rediss://:tok@master.cache.internal:6379/0"
    assert sorted(calls) == ["arn:db", "arn:redis"]


def test_resolve_without_secrets_never_calls_aws() -> None:
    cfg = Settings(database_url=PG, redis_url="redis://:pw@r:6379/0")

    out = resolve_connection_settings(cfg, fetch=lambda arn: pytest.fail("fetched a secret"))

    assert (out.database_url, out.redis_url) == (PG, "redis://:pw@r:6379/0")


# ------------------------------------------------------------------ Redis client


@pytest.mark.parametrize(("url", "conn_class"), [("redis://r:6379/0", Connection), ("rediss://r:6379/0", SSLConnection)])
def test_redis_client_uses_tls_for_rediss(url, conn_class) -> None:
    client = default_redis_factory(Settings(database_url=PG, redis_url=url))
    assert client.connection_pool.connection_class is conn_class


def test_app_startup_hands_resolved_redis_url_to_the_client(aws, settings, fake_redis) -> None:
    seen = {}

    def redis_factory(cfg):
        seen["url"] = cfg.redis_url
        return fake_redis

    cfg = settings.model_copy(update={"redis_url": "redis://cache:6379/0", "redis_tls": True,
                                      "redis_auth_secret_arn": "arn:redis"})
    app = create_app(settings=cfg, redis_factory=redis_factory, secret_fetcher=lambda arn: {"auth_token": "s3cret"})
    with TestClient(app):
        pass

    assert seen["url"] == "rediss://:s3cret@cache:6379/0"
