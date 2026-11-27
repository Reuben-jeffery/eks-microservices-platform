import json
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import boto3
import pytest
from fakeredis import FakeAsyncRedis
from fastapi.testclient import TestClient
from moto import mock_aws

from app.config import Settings
from app.main import create_app

REGION = "us-east-1"


def payment_result(
    order_id: uuid.UUID | str, detail_type: str = "PaymentSucceeded", event_id: str | None = None
) -> str:
    """The envelope EventBridge delivers to an SQS target."""
    return json.dumps({
        "version": "0", "id": event_id or str(uuid.uuid4()), "detail-type": detail_type, "source": "payments-svc",
        "account": "123456789012", "time": "2026-11-27T00:00:00Z", "region": REGION, "resources": [],
        "detail": {"order_id": str(order_id), "payment_id": str(uuid.uuid4()), "amount": "30.00", "currency": "USD",
                   "reason": None if detail_type == "PaymentSucceeded" else "card_declined"},
    })


@dataclass
class Aws:
    sqs: object
    notify_q: str

    def send(self, body: str) -> None:
        self.sqs.send_message(QueueUrl=self.notify_q, MessageBody=body)

    def depth(self) -> int:
        a = self.sqs.get_queue_attributes(
            QueueUrl=self.notify_q,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        return int(a["ApproximateNumberOfMessages"]) + int(a["ApproximateNumberOfMessagesNotVisible"])


@pytest.fixture
def aws(monkeypatch) -> Iterator[Aws]:
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        sqs = boto3.client("sqs", region_name=REGION)
        yield Aws(sqs=sqs, notify_q=sqs.create_queue(QueueName="notify-q")["QueueUrl"])


@pytest.fixture
def settings() -> Settings:
    return Settings(
        redis_url="redis://unused:6379/1",
        aws_endpoint_url=None,
        consumer_enabled=False,  # tests drive poll_once() directly
        poll_wait_seconds=0,
        visibility_timeout_seconds=0,  # undeleted messages are immediately receivable again
        readiness_timeout_seconds=1,
    )


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    return FakeAsyncRedis(decode_responses=True)


@pytest.fixture
def client(aws: Aws, settings: Settings, fake_redis: FakeAsyncRedis) -> Iterator[TestClient]:
    app = create_app(settings=settings, redis_factory=lambda _cfg: fake_redis)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def poll(client: TestClient):
    """One consumer iteration inside the app's event loop; returns messages deleted."""
    return lambda: client.portal.call(client.app.state.notifier.poll_once)


@pytest.fixture
def redis_call(client: TestClient, fake_redis: FakeAsyncRedis):
    return lambda name, *a: client.portal.call(getattr(fake_redis, name), *a)


@pytest.fixture
def sent(caplog):
    """Notifications sent so far, as LogRecords."""
    caplog.set_level(logging.INFO)
    return lambda: [r for r in caplog.records if getattr(r, "event", None) == "notification_sent"]
