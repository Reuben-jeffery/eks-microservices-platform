import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import app.main as main_mod
from app.models import Order, OutboxEvent


def unpublished():
    return (OutboxEvent.published_at.is_(None),)


# ------------------------------------------------------------------ write path: one transaction


def test_post_writes_order_and_outbox_row_without_calling_eventbridge(client, aws, order_payload, db_count) -> None:
    assert client.post("/orders", json=order_payload).status_code == 201

    assert db_count(Order) == 1
    assert db_count(OutboxEvent) == 1
    assert db_count(OutboxEvent, *unpublished()) == 1
    assert aws.published() == []  # nothing sent on the request path


def test_relay_publishes_order_created_and_marks_row(client, aws, order_payload, relay, db_count) -> None:
    order = client.post("/orders", json=order_payload).json()

    assert relay() == 1

    (event,) = aws.published()
    assert event["source"] == "orders-svc" and event["detail-type"] == "OrderCreated"
    assert event["detail"] == {"order_id": order["id"], "customer_id": "cust-123", "total": "30.00", "currency": "USD"}
    assert db_count(OutboxEvent, *unpublished()) == 0
    assert relay() == 0  # already published: nothing re-sent
    assert aws.published() == []


def test_relay_publishes_in_batches_of_10_oldest_first(client, aws, order_payload, relay, db_count) -> None:
    ids = [client.post("/orders", json={**order_payload, "customer_id": f"c{i}"}).json()["id"] for i in range(12)]

    assert relay() == 10
    assert relay() == 2
    assert relay() == 0

    published = []
    while batch := aws.published():
        published += [e["detail"]["order_id"] for e in batch]
    assert sorted(published) == sorted(ids)  # every order exactly once
    assert db_count(OutboxEvent, *unpublished()) == 0


# ------------------------------------------------------------------ publish failure


def test_publish_failure_keeps_row_unpublished_and_retries(
    client, aws, order_payload, relay, db_count, monkeypatch
) -> None:
    events = client.app.state.relay.events
    real_put_events = events.put_events

    def eventbridge_down(**_kw):
        raise ConnectionError("EventBridge unavailable")

    monkeypatch.setattr(events, "put_events", eventbridge_down)

    resp = client.post("/orders", json=order_payload)  # still accepted: no EventBridge call here
    assert resp.status_code == 201
    with pytest.raises(ConnectionError):
        relay()
    with pytest.raises(ConnectionError):
        relay()  # still failing: still unpublished
    assert db_count(OutboxEvent, *unpublished()) == 1
    assert aws.published() == []

    monkeypatch.setattr(events, "put_events", real_put_events)  # EventBridge is back
    assert relay() == 1

    (event,) = aws.published()
    assert event["detail"]["order_id"] == resp.json()["id"]
    assert db_count(OutboxEvent, *unpublished()) == 0


def test_partially_rejected_batch_only_marks_accepted_rows(
    client, aws, order_payload, relay, db_count, monkeypatch
) -> None:
    for i in range(3):
        client.post("/orders", json={**order_payload, "customer_id": f"c{i}"})
    events = client.app.state.relay.events
    real_put_events = events.put_events

    def second_entry_rejected(**kw):
        resp = real_put_events(Entries=[e for i, e in enumerate(kw["Entries"]) if i != 1])
        accepted = iter(resp["Entries"])
        entries = [
            {"ErrorCode": "InternalFailure", "ErrorMessage": "simulated"} if i == 1 else next(accepted)
            for i in range(len(kw["Entries"]))
        ]
        return {"FailedEntryCount": 1, "Entries": entries}

    monkeypatch.setattr(events, "put_events", second_entry_rejected)
    assert relay() == 2
    assert db_count(OutboxEvent, *unpublished()) == 1  # the rejected one waits for the next poll

    monkeypatch.setattr(events, "put_events", real_put_events)
    assert relay() == 1
    assert db_count(OutboxEvent, *unpublished()) == 0


# ------------------------------------------------------------------ crash before commit


def test_crash_before_commit_leaves_no_order_and_no_event(client, aws, order_payload, relay, db_count, monkeypatch) -> None:
    async def crash(self, *_a, **_kw):
        raise RuntimeError("process died before COMMIT")

    with monkeypatch.context() as m:  # scoped: don't undo the aws fixture's env patches
        m.setattr(AsyncSession, "commit", crash)
        with pytest.raises(RuntimeError, match="before COMMIT"):
            client.post("/orders", json=order_payload)

    assert db_count(Order) == 0
    assert db_count(OutboxEvent) == 0
    assert relay() == 0
    assert aws.published() == []


def test_failure_building_event_rolls_back_the_order(client, aws, order_payload, db_count, monkeypatch) -> None:
    def broken(_order):
        raise ValueError("cannot serialise event")

    monkeypatch.setattr(main_mod, "order_created_event", broken)
    with pytest.raises(ValueError):
        client.post("/orders", json=order_payload)

    assert db_count(Order) == 0  # no order without its event
    assert db_count(OutboxEvent) == 0


def test_end_to_end_with_relay_and_status_consumer(client, aws, order_payload, relay, poll) -> None:
    order_id = client.post("/orders", json=order_payload).json()["id"]
    relay()
    (event,) = aws.published()
    assert event["detail"]["order_id"] == order_id

    aws.send_payment_result(order_id, "PaymentSucceeded")  # what payments-svc would publish
    poll()

    assert client.get(f"/orders/{order_id}").json()["status"] == "PAID"
    assert uuid.UUID(order_id)
