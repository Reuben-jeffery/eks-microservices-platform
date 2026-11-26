import uuid

import pytest

import app.processor as processor_mod


def test_success_publishes_payment_succeeded_and_deletes_message(client, aws, poll) -> None:
    order_id = uuid.uuid4()
    aws.send_order_created(order_id, total="42.50")

    assert poll() == 1

    events = aws.published()
    assert [e["detail-type"] for e in events] == ["PaymentSucceeded"]
    detail = events[0]["detail"]
    assert detail["order_id"] == str(order_id)
    assert detail["amount"] == "42.50" and detail["currency"] == "USD" and detail["reason"] is None
    uuid.UUID(detail["payment_id"])
    assert events[0]["source"] == "payments-svc"
    assert aws.payments_q_depth() == 0  # deleted only after successful handling

    payment = client.get(f"/payments/{order_id}").json()
    assert payment["status"] == "SUCCEEDED" and payment["event_published"] is True


def test_failure_publishes_payment_failed(client, aws, poll, rng) -> None:
    rng.value = 0.95  # >= 0.9 -> declined
    order_id = uuid.uuid4()
    aws.send_order_created(order_id)

    assert poll() == 1

    (event,) = aws.published()
    assert event["detail-type"] == "PaymentFailed"
    assert event["detail"]["reason"] == "card_declined (simulated)"
    assert client.get(f"/payments/{order_id}").json()["status"] == "FAILED"


@pytest.mark.parametrize(("rate", "expected"), [(1.0, "PaymentSucceeded"), (0.0, "PaymentFailed")])
def test_success_rate_is_configurable(client, aws, poll, rng, rate, expected) -> None:
    client.app.state.processor.settings.payment_success_rate = rate
    rng.value = 0.5
    aws.send_order_created(uuid.uuid4())

    poll()

    assert [e["detail-type"] for e in aws.published()] == [expected]


def test_duplicate_delivery_charges_once_and_publishes_once(client, aws, poll, rng) -> None:
    order_id = uuid.uuid4()
    aws.send_order_created(order_id)
    aws.send_order_created(order_id)  # at-least-once delivery: same order twice

    deleted = poll() + poll()

    assert deleted == 2  # both copies removed from the queue
    assert rng.calls == 1  # simulated charge ran once
    assert len(aws.published()) == 1  # one result event
    assert client.get(f"/payments/{order_id}").status_code == 200


def test_publish_failure_keeps_message_and_retry_does_not_recharge(client, aws, poll, rng, monkeypatch) -> None:
    order_id = uuid.uuid4()
    aws.send_order_created(order_id)
    real_put_event = processor_mod.put_event

    async def eventbridge_down(*_a, **_kw):
        raise RuntimeError("EventBridge unavailable")

    monkeypatch.setattr(processor_mod, "put_event", eventbridge_down)
    assert poll() == 0  # not deleted
    assert aws.payments_q_depth() == 1
    first = client.get(f"/payments/{order_id}").json()
    assert first["event_published"] is False  # charged, not yet announced

    monkeypatch.setattr(processor_mod, "put_event", real_put_event)
    assert poll() == 1

    second = client.get(f"/payments/{order_id}").json()
    assert second["payment_id"] == first["payment_id"]  # same payment, not a new charge
    assert second["event_published"] is True
    assert rng.calls == 1
    assert len(aws.published()) == 1
    assert aws.payments_q_depth() == 0


@pytest.mark.parametrize("body", ["not json", '{"detail-type":"OrderCreated","detail":{}}', '{"detail-type":"Other","detail":{"order_id":"x"}}'])
def test_poison_message_is_not_deleted(client, aws, poll, body) -> None:
    aws.sqs.send_message(QueueUrl=aws.payments_q, MessageBody=body)

    assert poll() == 0
    assert aws.payments_q_depth() == 1  # left for SQS to move to the DLQ
    assert aws.published() == []


def test_parse_rejects_bad_uuid() -> None:
    with pytest.raises(processor_mod.PoisonMessage):
        processor_mod.parse_order_created('{"detail-type":"OrderCreated","detail":{"order_id":"nope","total":"1"}}')
