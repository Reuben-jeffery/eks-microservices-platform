import uuid

import pytest

import app.main as main_mod
from app.events import cache_key


# ------------------------------------------------------------------ publishing


def test_create_order_publishes_order_created(client, aws, order_payload) -> None:
    order = client.post("/orders", json=order_payload).json()

    (event,) = aws.published()
    assert event["source"] == "orders-svc"
    assert event["detail-type"] == "OrderCreated"
    assert event["detail"] == {"order_id": order["id"], "customer_id": "cust-123", "total": "30.00", "currency": "USD"}


def test_order_is_saved_even_if_publish_fails(client, aws, order_payload, monkeypatch) -> None:
    async def eventbridge_down(*_a, **_kw):
        raise RuntimeError("EventBridge unavailable")

    monkeypatch.setattr(main_mod, "publish_order_created", eventbridge_down)

    resp = client.post("/orders", json=order_payload)

    assert resp.status_code == 201
    assert client.get(f"/orders/{resp.json()['id']}").json()["status"] == "PENDING"
    assert aws.published() == []


# ------------------------------------------------------------------ consuming


@pytest.mark.parametrize(("detail_type", "expected"), [("PaymentSucceeded", "PAID"), ("PaymentFailed", "FAILED")])
def test_payment_result_updates_status_and_invalidates_cache(
    client, aws, poll, order_payload, fake_redis, detail_type, expected
) -> None:
    order_id = client.post("/orders", json=order_payload).json()["id"]
    assert client.get(f"/orders/{order_id}").json()["status"] == "PENDING"  # now cached
    assert client.portal.call(fake_redis.exists, cache_key(uuid.UUID(order_id))) == 1

    aws.send_payment_result(order_id, detail_type)
    assert poll() == 1

    assert client.portal.call(fake_redis.exists, cache_key(uuid.UUID(order_id))) == 0  # invalidated
    resp = client.get(f"/orders/{order_id}")
    assert resp.headers["X-Cache"] == "MISS"
    assert resp.json()["status"] == expected
    assert aws.status_q_depth() == 0


def test_duplicate_result_is_idempotent(client, aws, poll, order_payload) -> None:
    order_id = client.post("/orders", json=order_payload).json()["id"]
    aws.send_payment_result(order_id, "PaymentSucceeded")
    aws.send_payment_result(order_id, "PaymentSucceeded")

    assert poll() + poll() == 2

    assert client.get(f"/orders/{order_id}").json()["status"] == "PAID"
    assert aws.status_q_depth() == 0


def test_terminal_status_is_not_overwritten(client, aws, poll, order_payload) -> None:
    order_id = client.post("/orders", json=order_payload).json()["id"]
    aws.send_payment_result(order_id, "PaymentSucceeded")
    poll()
    aws.send_payment_result(order_id, "PaymentFailed")  # late/conflicting event

    assert poll() == 1  # acknowledged...

    assert client.get(f"/orders/{order_id}").json()["status"] == "PAID"  # ...but ignored


def test_unknown_order_is_retried_not_deleted(client, aws, poll) -> None:
    aws.send_payment_result(uuid.uuid4(), "PaymentSucceeded")

    assert poll() == 0
    assert aws.status_q_depth() == 1  # retried, then dead-lettered by SQS


@pytest.mark.parametrize("body", ["{not json", '{"detail-type":"OrderCreated","detail":{"order_id":"x"}}'])
def test_poison_message_is_left_for_dlq(client, aws, poll, body) -> None:
    aws.sqs.send_message(QueueUrl=aws.status_q, MessageBody=body)

    assert poll() == 0
    assert aws.status_q_depth() == 1


def test_cache_invalidation_failure_still_acks(client, aws, poll, order_payload, fake_redis, monkeypatch) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    order_id = client.post("/orders", json=order_payload).json()["id"]

    async def broken(*_a, **_kw):
        raise RedisConnectionError("redis unavailable")

    monkeypatch.setattr(fake_redis, "delete", broken)
    aws.send_payment_result(order_id, "PaymentSucceeded")

    assert poll() == 1  # DB is the source of truth; cache expires within the TTL
