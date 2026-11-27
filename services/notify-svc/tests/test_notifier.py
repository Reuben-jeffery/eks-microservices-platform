import uuid

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.notifier import DONE, PROCESSING, dedupe_key
from tests.conftest import payment_result

# ------------------------------------------------------------------ happy path


@pytest.mark.parametrize(
    ("detail_type", "template", "level"),
    [("PaymentSucceeded", "Order {} confirmed", "INFO"), ("PaymentFailed", "Order {} payment failed", "WARNING")],
)
def test_payment_result_sends_one_notification(client, aws, poll, sent, detail_type, template, level) -> None:
    order_id, event_id = uuid.uuid4(), str(uuid.uuid4())
    aws.send(payment_result(order_id, detail_type, event_id))

    assert poll() == 1

    (record,) = sent()
    assert record.getMessage() == template.format(order_id)
    assert record.levelname == level
    assert record.order_id == str(order_id)
    assert record.event_id == event_id
    assert record.detail_type == detail_type
    assert aws.depth() == 0  # deleted after handling


def test_dedupe_key_is_marked_done_with_24h_ttl(client, aws, poll, redis_call) -> None:
    event_id = str(uuid.uuid4())
    aws.send(payment_result(uuid.uuid4(), event_id=event_id))
    poll()

    assert redis_call("get", dedupe_key(event_id)) == DONE
    assert 86_390 < redis_call("ttl", dedupe_key(event_id)) <= 86_400


# ------------------------------------------------------------------ idempotency


def test_same_event_delivered_twice_notifies_once(client, aws, poll, sent, caplog) -> None:
    body = payment_result(uuid.uuid4())
    aws.send(body)
    aws.send(body)  # SQS at-least-once / EventBridge retry

    assert poll() + poll() == 2  # both messages acknowledged...

    assert len(sent()) == 1  # ...but only one notification
    assert [r for r in caplog.records if getattr(r, "event", None) == "duplicate_skipped"]
    assert aws.depth() == 0


def test_redelivery_after_failed_delete_is_deduped(client, aws, poll, sent, monkeypatch) -> None:
    aws.send(payment_result(uuid.uuid4()))
    real_delete = aws.sqs.delete_message
    monkeypatch.setattr(client.app.state.sqs, "delete_message", lambda **_kw: (_ for _ in ()).throw(OSError("timeout")))

    assert poll() == 0  # notified, but the delete failed: message comes back
    assert aws.depth() == 1

    monkeypatch.setattr(client.app.state.sqs, "delete_message", real_delete)
    assert poll() == 1  # redelivered -> recognised as duplicate -> deleted

    assert len(sent()) == 1
    assert aws.depth() == 0


def test_different_events_for_the_same_order_each_notify(client, aws, poll, sent) -> None:
    order_id = uuid.uuid4()
    aws.send(payment_result(order_id, "PaymentFailed"))
    aws.send(payment_result(order_id, "PaymentSucceeded"))  # a distinct event (new id)

    poll(), poll()

    assert len(sent()) == 2  # dedupe is by event id, not order id


def test_event_claimed_by_another_worker_is_left_on_queue(client, aws, poll, sent, redis_call) -> None:
    event_id = str(uuid.uuid4())
    redis_call("set", dedupe_key(event_id), PROCESSING)  # another replica is mid-send
    aws.send(payment_result(uuid.uuid4(), event_id=event_id))

    assert poll() == 0
    assert sent() == []
    assert aws.depth() == 1  # retried after the visibility timeout


# ------------------------------------------------------------------ failures keep the message


def test_redis_down_sends_nothing_and_keeps_message(client, aws, poll, sent, fake_redis, monkeypatch) -> None:
    async def down(*_a, **_kw):
        raise RedisConnectionError("redis unavailable")

    aws.send(payment_result(uuid.uuid4()))
    with monkeypatch.context() as m:
        m.setattr(fake_redis, "set", down)
        assert poll() == 0
        assert sent() == []  # can't prove it's not a duplicate -> don't send
        assert aws.depth() == 1

    assert poll() == 1  # Redis back
    assert len(sent()) == 1


def test_send_failure_releases_claim_and_retries(client, aws, poll, sent, redis_call) -> None:
    notifier = client.app.state.notifier
    real_send, calls = notifier.send, []

    async def flaky(result):
        calls.append(result)
        if len(calls) == 1:
            raise TimeoutError("email provider timed out")
        await real_send(result)

    notifier.send = flaky
    event_id = str(uuid.uuid4())
    aws.send(payment_result(uuid.uuid4(), event_id=event_id))

    assert poll() == 0
    assert redis_call("get", dedupe_key(event_id)) is None  # claim released
    assert aws.depth() == 1

    assert poll() == 1
    assert len(calls) == 2 and len(sent()) == 1
    assert redis_call("get", dedupe_key(event_id)) == DONE


# ------------------------------------------------------------------ poison


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        payment_result(uuid.uuid4(), "OrderCreated"),  # wrong detail-type
        payment_result("not-a-uuid"),
        '{"detail-type":"PaymentSucceeded","detail":{"order_id":"%s"}}' % uuid.uuid4(),  # no event id
    ],
)
def test_poison_message_is_left_for_dlq(client, aws, poll, sent, body) -> None:
    aws.send(body)

    assert poll() == 0
    assert sent() == []
    assert aws.depth() == 1  # SQS moves it to notify-q-dlq after maxReceiveCount
