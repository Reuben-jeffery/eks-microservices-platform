import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from app.config import Settings
from app.main import create_app

REGION = "us-east-1"


@dataclass
class Aws:
    sqs: object
    events: object
    payments_q: str
    results_q: str  # captures everything payments-svc publishes

    def send_order_created(self, order_id: uuid.UUID | str, total: str = "30.00", currency: str = "USD") -> None:
        # Same envelope EventBridge delivers to an SQS target.
        body = {
            "version": "0", "id": str(uuid.uuid4()), "detail-type": "OrderCreated", "source": "orders-svc",
            "account": "123456789012", "time": "2026-11-26T00:00:00Z", "region": REGION, "resources": [],
            "detail": {"order_id": str(order_id), "customer_id": "cust-1", "total": total, "currency": currency},
        }
        self.sqs.send_message(QueueUrl=self.payments_q, MessageBody=json.dumps(body))

    def published(self) -> list[dict]:
        resp = self.sqs.receive_message(QueueUrl=self.results_q, MaxNumberOfMessages=10, WaitTimeSeconds=0)
        return [json.loads(m["Body"]) for m in resp.get("Messages", [])]

    def payments_q_depth(self) -> int:
        attrs = self.sqs.get_queue_attributes(
            QueueUrl=self.payments_q,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        return int(attrs["ApproximateNumberOfMessages"]) + int(attrs["ApproximateNumberOfMessagesNotVisible"])


@pytest.fixture
def aws(monkeypatch) -> Iterator[Aws]:
    # Dummy credentials for moto; make sure nothing points boto3 at a real endpoint.
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    with mock_aws():
        sqs, events = boto3.client("sqs", region_name=REGION), boto3.client("events", region_name=REGION)
        events.create_event_bus(Name="orders-bus")
        payments_q = sqs.create_queue(QueueName="payments-q")["QueueUrl"]
        results_q = sqs.create_queue(QueueName="results-q")["QueueUrl"]
        results_arn = sqs.get_queue_attributes(QueueUrl=results_q, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        events.put_rule(Name="capture", EventBusName="orders-bus",
                        EventPattern=json.dumps({"source": ["payments-svc"]}))
        events.put_targets(Rule="capture", EventBusName="orders-bus", Targets=[{"Id": "q", "Arn": results_arn}])
        yield Aws(sqs=sqs, events=events, payments_q=payments_q, results_q=results_q)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        aws_endpoint_url=None,
        consumer_enabled=False,  # tests drive poll_once() directly
        poll_wait_seconds=0,
        visibility_timeout_seconds=0,  # failed messages are immediately receivable again
        payment_success_rate=0.9,
    )


class Rng:
    """Deterministic stand-in for random.random that records calls."""

    def __init__(self, value: float) -> None:
        self.value, self.calls = value, 0

    def __call__(self) -> float:
        self.calls += 1
        return self.value


@pytest.fixture
def rng() -> Rng:
    return Rng(0.10)  # < 0.9 -> success by default


@pytest.fixture
def client(aws: Aws, settings: Settings, rng: Rng) -> Iterator[TestClient]:
    app = create_app(settings=settings, rng=rng)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def poll(client: TestClient):
    """Run one consumer iteration inside the app's event loop."""
    return lambda: client.portal.call(client.app.state.processor.poll_once)
