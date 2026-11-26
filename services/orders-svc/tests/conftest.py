import json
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


@dataclass
class Aws:
    sqs: object
    events: object
    status_q: str  # orders-status-q (consumed by orders-svc)
    published_q: str  # captures what orders-svc publishes

    def published(self) -> list[dict]:
        resp = self.sqs.receive_message(QueueUrl=self.published_q, MaxNumberOfMessages=10, WaitTimeSeconds=0)
        return [json.loads(m["Body"]) for m in resp.get("Messages", [])]

    def send_payment_result(self, order_id: uuid.UUID | str, detail_type: str = "PaymentSucceeded") -> None:
        body = {
            "version": "0", "id": str(uuid.uuid4()), "detail-type": detail_type, "source": "payments-svc",
            "account": "123456789012", "time": "2026-11-26T00:00:00Z", "region": REGION, "resources": [],
            "detail": {"order_id": str(order_id), "payment_id": str(uuid.uuid4()), "amount": "30.00",
                       "currency": "USD", "reason": None},
        }
        self.sqs.send_message(QueueUrl=self.status_q, MessageBody=json.dumps(body))

    def status_q_depth(self) -> int:
        a = self.sqs.get_queue_attributes(
            QueueUrl=self.status_q,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        return int(a["ApproximateNumberOfMessages"]) + int(a["ApproximateNumberOfMessagesNotVisible"])


@pytest.fixture
def aws(monkeypatch) -> Iterator[Aws]:
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        sqs, events = boto3.client("sqs", region_name=REGION), boto3.client("events", region_name=REGION)
        events.create_event_bus(Name="orders-bus")
        status_q = sqs.create_queue(QueueName="orders-status-q")["QueueUrl"]
        published_q = sqs.create_queue(QueueName="published-q")["QueueUrl"]
        arn = sqs.get_queue_attributes(QueueUrl=published_q, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        events.put_rule(Name="capture", EventBusName="orders-bus", EventPattern=json.dumps({"source": ["orders-svc"]}))
        events.put_targets(Rule="capture", EventBusName="orders-bus", Targets=[{"Id": "q", "Arn": arn}])
        yield Aws(sqs=sqs, events=events, status_q=status_q, published_q=published_q)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="redis://unused:6379/0",
        cache_ttl_seconds=60,
        readiness_timeout_seconds=1,
        aws_endpoint_url=None,
        consumer_enabled=False,  # tests drive poll_once() directly
        outbox_relay_enabled=False,  # ...and relay.poll_once()
        poll_wait_seconds=0,
        visibility_timeout_seconds=0,
        db_auto_create_schema=True,  # SQLite in tests; Alembic owns the real schema
    )


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    return FakeAsyncRedis(decode_responses=True)


@pytest.fixture
def client(aws: Aws, settings: Settings, fake_redis: FakeAsyncRedis) -> Iterator[TestClient]:
    app = create_app(settings=settings, redis_factory=lambda _cfg: fake_redis)
    with TestClient(app) as c:  # runs the lifespan (engine, schema, redis, AWS clients)
        yield c


@pytest.fixture
def poll(client: TestClient):
    """One orders-status-q consumer iteration."""
    return lambda: client.portal.call(client.app.state.consumer.poll_once)


@pytest.fixture
def relay(client: TestClient):
    """One outbox relay iteration (publish up to one batch)."""
    return lambda: client.portal.call(client.app.state.relay.poll_once)


@pytest.fixture
def db_count(client: TestClient):
    """Count rows straight from the database: db_count(Model, *where)."""
    from sqlalchemy import func, select

    async def _count(model, *where) -> int:
        async with client.app.state.sessions() as s:
            return await s.scalar(select(func.count()).select_from(model).where(*where))

    return lambda model, *where: client.portal.call(_count, model, *where)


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
