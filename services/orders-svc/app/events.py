"""EventBridge publishing and the orders-status-q consumer."""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Order, OrderStatus

logger = logging.getLogger("orders-svc.events")

PAYMENT_RESULT_STATUS = {"PaymentSucceeded": OrderStatus.PAID, "PaymentFailed": OrderStatus.FAILED}


@dataclass
class AwsClients:
    sqs: Any
    events: Any


def make_aws_clients(settings: Settings) -> AwsClients:
    """boto3 is synchronous: every call goes through asyncio.to_thread."""
    cfg = Config(
        region_name=settings.aws_region,
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=2,
        read_timeout=settings.poll_wait_seconds + 5,  # must exceed the long-poll wait
    )
    kwargs = {"endpoint_url": settings.aws_endpoint_url, "config": cfg}
    return AwsClients(sqs=boto3.client("sqs", **kwargs), events=boto3.client("events", **kwargs))


def cache_key(order_id: uuid.UUID) -> str:
    return f"orders:v1:{order_id}"


async def publish_order_created(events: Any, settings: Settings, order: Order) -> str:
    detail = {
        "order_id": str(order.id),
        "customer_id": order.customer_id,
        "total": str(order.total),
        "currency": order.currency,
    }
    resp = await asyncio.to_thread(
        events.put_events,
        Entries=[{
            "EventBusName": settings.event_bus_name,
            "Source": settings.event_source,
            "DetailType": "OrderCreated",
            "Detail": json.dumps(detail),
        }],
    )
    entry = resp["Entries"][0]
    if resp.get("FailedEntryCount", 0) or "EventId" not in entry:
        raise RuntimeError(f"EventBridge rejected OrderCreated: {entry.get('ErrorCode')} {entry.get('ErrorMessage')}")
    return entry["EventId"]


class PoisonMessage(Exception):
    """Can never be processed; left on the queue so SQS dead-letters it."""


def parse_payment_result(body: str) -> tuple[uuid.UUID, OrderStatus, str]:
    try:
        envelope = json.loads(body)
        detail_type = envelope["detail-type"]
        if detail_type not in PAYMENT_RESULT_STATUS:
            raise PoisonMessage(f"unexpected detail-type {detail_type!r}")
        return uuid.UUID(envelope["detail"]["order_id"]), PAYMENT_RESULT_STATUS[detail_type], detail_type
    except PoisonMessage:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PoisonMessage(f"cannot parse payment result: {exc!r}") from exc


class OrderStatusConsumer:
    """Long-polls orders-status-q and applies PaymentSucceeded/PaymentFailed.

    Per message:
      1. UPDATE orders SET status=PAID|FAILED WHERE id=:id AND status='PENDING'
         (conditional, so redeliveries and duplicates are no-ops).
      2. Delete the Redis cache key so the next GET sees the new status.
      3. Delete the SQS message, only after 1 succeeded.
    """

    def __init__(
        self, *, sqs: Any, queue_url: str, sessions: async_sessionmaker[AsyncSession], redis: Redis, settings: Settings
    ) -> None:
        self.sqs, self.queue_url, self.sessions, self.redis, self.settings = sqs, queue_url, sessions, redis, settings

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("consuming %s", self.queue_url)
        backoff = 1.0
        while not stop.is_set():
            try:
                await self.poll_once()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.error("poll failed: %r (retrying in %.0fs)", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def poll_once(self) -> int:
        resp = await asyncio.to_thread(
            self.sqs.receive_message,
            QueueUrl=self.queue_url,
            MaxNumberOfMessages=self.settings.poll_max_messages,
            WaitTimeSeconds=self.settings.poll_wait_seconds,
            VisibilityTimeout=self.settings.visibility_timeout_seconds,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )
        deleted = 0
        for msg in resp.get("Messages", []):
            receive_count = msg.get("Attributes", {}).get("ApproximateReceiveCount", "?")
            try:
                await self.handle(msg["Body"])
            except PoisonMessage as exc:
                logger.error("poison message %s (receive #%s): %s; leaving for DLQ", msg["MessageId"], receive_count, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                logger.error("failed message %s (receive #%s): %r; will retry", msg["MessageId"], receive_count, exc)
                continue
            await asyncio.to_thread(self.sqs.delete_message, QueueUrl=self.queue_url, ReceiptHandle=msg["ReceiptHandle"])
            deleted += 1
        return deleted

    async def handle(self, body: str) -> None:
        order_id, new_status, detail_type = parse_payment_result(body)
        async with self.sessions() as session:
            result = await session.execute(
                update(Order)
                .where(Order.id == order_id, Order.status == OrderStatus.PENDING)
                .values(status=new_status)
            )
            await session.commit()
            if result.rowcount == 0:
                current = await session.get(Order, order_id)
                if current is None:
                    # Shouldn't happen (we publish after commit). Retry, then DLQ.
                    raise LookupError(f"order {order_id} not found")
                if current.status is new_status:
                    logger.info("order %s already %s; duplicate %s ignored", order_id, new_status.value, detail_type)
                else:
                    logger.warning(
                        "order %s is %s; ignoring %s (only PENDING orders change)", order_id, current.status.value, detail_type
                    )
                return

        logger.info("order %s PENDING -> %s (%s)", order_id, new_status.value, detail_type)
        try:
            await self.redis.delete(cache_key(order_id))
        except RedisError as exc:  # stale for at most cache_ttl_seconds
            logger.warning("cache invalidation failed for %s: %r", order_id, exc)
