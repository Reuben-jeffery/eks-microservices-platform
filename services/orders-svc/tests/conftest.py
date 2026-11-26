from collections.abc import Iterator

import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="redis://unused:6379/0",
        cache_ttl_seconds=60,
        readiness_timeout_seconds=1,
    )


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    return FakeAsyncRedis(decode_responses=True)


@pytest.fixture
def client(settings: Settings, fake_redis: FakeAsyncRedis) -> Iterator[TestClient]:
    app = create_app(settings=settings, redis_factory=lambda _cfg: fake_redis)
    with TestClient(app) as c:  # runs the lifespan (engine, schema, redis)
        yield c


@pytest.fixture
def order_payload() -> dict:
    return {
        "customer_id": "cust-123",
        "currency": "USD",
        "items": [
            {"sku": "SKU-1", "quantity": 2, "unit_price": "12.50"},
            {"sku": "SKU-2", "quantity": 1, "unit_price": "5.00"},
        ],
    }
