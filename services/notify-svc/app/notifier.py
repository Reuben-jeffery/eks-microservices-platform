"""notify-q consumer: one notification per payment-result event.

Idempotency is keyed by the EventBridge event id (the envelope's ``id``), so
SQS redeliveries of the same event never notify twice:

  1. SET notify:v1:event:<id> "processing" NX EX <claim ttl>
       - not set and value is "done"       -> duplicate: delete the message
       - not set and value is "processing" -> another worker has it: leave it
  2. send the notification
       - on failure: release the claim, keep the message (SQS retries, then DLQ)
  3. SET notify:v1:event:<id> "done" EX 24h
  4. delete the SQS message (only after 1-3 succeeded)

Redis unreachable -> nothing is sent and the message stays on the queue.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

from app.config import Settings

logger = logging.getLogger("notify-svc.consumer")
notifications = logging.getLogger("notify-svc.notifications")

TEMPLATES = {"PaymentSucceeded": "Order {order_id} confirmed", "PaymentFailed": "Order {order_id} payment failed"}
PROCESSING, DONE = "processing", "done"


def dedupe_key(event_id: str) -> str:
    return f"notify:v1:event:{event_id}"


@dataclass(frozen=True)
class PaymentResult:
    event_id: str
    detail_type: str
    order_id: uuid.UUID
    reason: str | None = None

    @property
    def text(self) -> str:
        return TEMPLATES[self.detail_type].format(order_id=self.order_id)


class PoisonMessage(Exception):
    """Can never be processed; left on the queue so SQS dead-letters it."""


class InFlight(Exception):
    """Another worker holds the claim for this event; retry after the visibility timeout."""


def parse_payment_result(body: str) -> PaymentResult:
    try:
        envelope = json.loads(body)
        detail_type = envelope["detail-type"]
        if detail_type not in TEMPLATES:
            raise PoisonMessage(f"unexpected detail-type {detail_type!r}")
        event_id = envelope["id"]
        if not isinstance(event_id, str) or not event_id:
            raise PoisonMessage("missing event id")
        detail = envelope["detail"]
        return PaymentResult(event_id, detail_type, uuid.UUID(detail["order_id"]), detail.get("reason"))
    except PoisonMessage:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PoisonMessage(f"cannot parse payment result: {exc!r}") from exc


async def log_notification(result: PaymentResult) -> None:
    """The notification channel for now: a structured log line.
    Swap for SES/SNS later; the idempotency logic doesn't change."""
    level = logging.INFO if result.detail_type == "PaymentSucceeded" else logging.WARNING
    notifications.log(
        level,
        result.text,
        extra={"event": "notification_sent", "order_id": str(result.order_id), "event_id": result.event_id,
               "detail_type": result.detail_type, "reason": result.reason},
    )


class Notifier:
    def __init__(
        self,
        *,
        sqs: Any,
        queue_url: str,
        redis: Redis,
        settings: Settings,
        send: Callable[[PaymentResult], Awaitable[None]] = log_notification,
    ) -> None:
        self.sqs, self.queue_url, self.redis, self.settings, self.send = sqs, queue_url, redis, settings, send

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("consuming %s", self.queue_url, extra={"queue_url": self.queue_url})
        backoff = 1.0
        while not stop.is_set():
            try:
                await self.poll_once()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep consuming after transient errors
                logger.error("poll failed: %r (retrying in %.0fs)", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def poll_once(self) -> int:
        """Receive one batch and handle each message. Returns messages deleted."""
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
            ctx = {"message_id": msg["MessageId"],
                   "receive_count": msg.get("Attributes", {}).get("ApproximateReceiveCount")}
            try:
                await self.handle(msg["Body"], ctx)
            except PoisonMessage as exc:
                logger.error("poison message: %s; leaving for DLQ", exc, extra={"event": "poison", **ctx})
                continue
            except InFlight:
                logger.info("event in flight elsewhere; will retry", extra={"event": "in_flight", **ctx})
                continue
            except Exception as exc:  # noqa: BLE001
                logger.error("handling failed: %r; will retry", exc, extra={"event": "retry", **ctx})
                continue
            try:
                await asyncio.to_thread(self.sqs.delete_message, QueueUrl=self.queue_url, ReceiptHandle=msg["ReceiptHandle"])
            except Exception as exc:  # noqa: BLE001 - redelivery is deduped by event id
                logger.error("delete failed: %r; redelivery will be deduped", exc, extra={"event": "delete_failed", **ctx})
                continue
            deleted += 1
        return deleted

    async def handle(self, body: str, ctx: dict | None = None) -> str:
        """Returns "sent" or "duplicate"; raises to leave the message on the queue."""
        result = parse_payment_result(body)
        fields = {"order_id": str(result.order_id), "event_id": result.event_id,
                  "detail_type": result.detail_type, **(ctx or {})}
        key = dedupe_key(result.event_id)

        if not await self.redis.set(key, PROCESSING, nx=True, ex=self.settings.claim_ttl_seconds):
            if await self.redis.get(key) == DONE:
                logger.info("duplicate event %s for order %s; already notified", result.event_id, result.order_id,
                            extra={"event": "duplicate_skipped", **fields})
                return "duplicate"
            raise InFlight(result.event_id)

        try:
            await self.send(result)
        except BaseException:
            try:
                await self.redis.delete(key)  # let the retry send it
            except Exception:  # noqa: BLE001 - the claim expires on its own
                pass
            raise
        await self.redis.set(key, DONE, ex=self.settings.dedupe_ttl_seconds)
        return "sent"
