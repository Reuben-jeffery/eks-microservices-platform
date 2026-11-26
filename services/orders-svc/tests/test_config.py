import pytest
from pydantic import ValidationError

from app.config import Settings


def test_settings_read_from_env(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/orders")
    monkeypatch.setenv("REDIS_URL", "redis://:p@cache:6379/0")
    monkeypatch.setenv("CACHE_TTL_SECONDS", "30")

    s = Settings()

    assert s.database_url == "postgresql+asyncpg://u:p@db:5432/orders"
    assert s.redis_url == "redis://:p@cache:6379/0"
    assert s.cache_ttl_seconds == 30


def test_settings_default_cache_ttl_is_60(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db/orders")
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379/0")

    assert Settings().cache_ttl_seconds == 60


def test_settings_fail_fast_without_required_env(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    with pytest.raises(ValidationError) as exc:
        Settings()

    missing = {e["loc"][0] for e in exc.value.errors()}
    assert missing == {"database_url", "redis_url"}
