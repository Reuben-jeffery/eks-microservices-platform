import uuid

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.main import cache_key

# ------------------------------------------------------------------ POST /orders


def test_create_order_returns_201_pending_with_computed_total(client: TestClient, order_payload: dict) -> None:
    resp = client.post("/orders", json=order_payload)

    assert resp.status_code == 201
    body = resp.json()
    uuid.UUID(body["id"])  # server-generated UUID
    assert body["status"] == "PENDING"
    assert body["customer_id"] == "cust-123"
    assert body["total"] == "30.00"  # 2 x 12.50 + 1 x 5.00
    assert body["currency"] == "USD"
    assert len(body["items"]) == 2
    assert body["created_at"]


@pytest.mark.parametrize(
    ("mutate", "field"),
    [
        (lambda p: p.pop("customer_id"), "customer_id"),
        (lambda p: p.update(customer_id="   "), "customer_id"),
        (lambda p: p.update(items=[]), "items"),
        (lambda p: p["items"][0].update(quantity=0), "quantity"),
        (lambda p: p["items"][0].update(unit_price="-1.00"), "unit_price"),
        (lambda p: p["items"][0].update(unit_price="1.999"), "unit_price"),
        (lambda p: p["items"][0].update(sku="bad sku!"), "sku"),
        (lambda p: p.update(currency="usd"), "currency"),
        (lambda p: p.update(status="CONFIRMED"), "status"),  # clients can't set status
    ],
)
def test_create_order_rejects_invalid_payload(client: TestClient, order_payload: dict, mutate, field: str) -> None:
    mutate(order_payload)

    resp = client.post("/orders", json=order_payload)

    assert resp.status_code == 422
    assert any(field in [str(p) for p in err["loc"]] for err in resp.json()["detail"])


# ------------------------------------------------------------------ GET /orders/{id}


def test_get_order_miss_then_hit_with_60s_ttl(client: TestClient, order_payload: dict, fake_redis) -> None:
    created = client.post("/orders", json=order_payload).json()
    order_id = created["id"]

    first = client.get(f"/orders/{order_id}")
    second = client.get(f"/orders/{order_id}")

    assert first.status_code == second.status_code == 200
    assert first.headers["X-Cache"] == "MISS"
    assert second.headers["X-Cache"] == "HIT"
    assert first.json() == second.json() == created

    ttl = client.portal.call(fake_redis.ttl, cache_key(uuid.UUID(order_id)))
    assert 0 < ttl <= 60


def test_get_order_unknown_id_returns_404(client: TestClient) -> None:
    resp = client.get(f"/orders/{uuid.uuid4()}")

    assert resp.status_code == 404
    assert resp.json() == {"detail": "order not found"}


def test_get_order_invalid_uuid_returns_422(client: TestClient) -> None:
    assert client.get("/orders/not-a-uuid").status_code == 422


def test_get_order_falls_back_to_db_when_redis_is_down(
    client: TestClient, order_payload: dict, fake_redis, monkeypatch
) -> None:
    order_id = client.post("/orders", json=order_payload).json()["id"]

    async def broken(*_args, **_kwargs):
        raise RedisConnectionError("redis unavailable")

    monkeypatch.setattr(fake_redis, "get", broken)
    monkeypatch.setattr(fake_redis, "set", broken)

    resp = client.get(f"/orders/{order_id}")

    assert resp.status_code == 200
    assert resp.json()["id"] == order_id
    assert resp.headers["X-Cache"] == "MISS"


# ------------------------------------------------------------------ probes


def test_healthz_is_ok(client: TestClient) -> None:
    resp = client.get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_ok_when_db_and_redis_answer(client: TestClient) -> None:
    resp = client.get("/readyz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}


def test_readyz_503_when_redis_down_but_healthz_still_ok(client: TestClient, fake_redis, monkeypatch) -> None:
    async def broken_ping(*_args, **_kwargs):
        raise RedisConnectionError("redis unavailable")

    monkeypatch.setattr(fake_redis, "ping", broken_ping)

    ready = client.get("/readyz")
    live = client.get("/healthz")

    assert ready.status_code == 503
    assert ready.json()["checks"] == {"database": "ok", "redis": "error: ConnectionError"}
    assert live.status_code == 200  # liveness must not depend on Redis


def test_readyz_503_when_database_down(client: TestClient, monkeypatch) -> None:
    class UnreachableEngine:  # AsyncEngine uses __slots__, so swap the whole object
        def connect(self):
            raise OSError("database unavailable")

    monkeypatch.setattr(client.app.state, "engine", UnreachableEngine())

    resp = client.get("/readyz")

    assert resp.status_code == 503
    assert resp.json()["checks"]["database"] == "error: OSError"
    assert resp.json()["checks"]["redis"] == "ok"
