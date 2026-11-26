import asyncio
import json
import logging
import random
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.aws import put_event
from app.config import Settings
from app.models import Payment, PaymentStatus

logger = logging.getLogger("payments-svc.processor")


class PoisonMessage(Exception):
    """Message can never be processed (bad JSON / missing fields). It is left on
    the queue so SQS moves it to the DLQ after maxReceiveCount attempts."""


def parse_order_created(body: str) -> tuple[uuid.UUID, Decimal, str]:
    try:
        envelope = json.loads(body)
        detail = envelope["detail"]
        if envelope.get("detail-type") != "OrderCreated":
            raise PoisonMessage(f"unexpected detail-type {envelope.get('detail-type')!r}")
        return uuid.UUID(detail["order_id"]), Decimal(str(detail["total"])), str(detail.get("currency", "USD"))
    except PoisonMessage:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PoisonMessage(f"cannot parse OrderCreated: {exc!r}") from exc


class PaymentProcessor:
    """Consumes OrderCreated from payments-q.

    Per message (idempotent by order_id):
      1. Look up the payment for this order. If none exists, simulate the
         charge and INSERT it (order_id is the primary key, so a concurrent or
         redelivered message can never create a second payment).
      2. If the result event hasn't been published yet, publish it and mark
         the row published.
      3. Only then delete the SQS message.
    A crash at any step leaves the message on the queue; redelivery resumes
    from the stored state without charging again.
    """

    def __init__(
        self,
        *,
        sqs: Any,
        events: Any,
        queue_url: str,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.sqs = sqs
        self.events = events
        self.queue_url = queue_url
        self.sessions = sessions
        self.settings = settings
        self.rng = rng

    # ------------------------------------------------------------------ loop

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("consuming %s", self.queue_url)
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

    # ------------------------------------------------------------------ one message

    async def handle(self, body: str) -> Payment:
        order_id, amount, currency = parse_order_created(body)
        payment = await self._get_or_create_payment(order_id, amount, currency)
        if not payment.event_published:
            await self._publish(payment)
        else:
            logger.info("order %s already processed (%s); duplicate delivery, nothing to do", order_id, payment.status.value)
        return payment

    async def _get_or_create_payment(self, order_id: uuid.UUID, amount: Decimal, currency: str) -> Payment:
        async with self.sessions() as session:
            existing = await session.get(Payment, order_id)
            if existing is not None:
                return existing

            if self.settings.payment_processing_delay_seconds:
                await asyncio.sleep(self.settings.payment_processing_delay_seconds)
            succeeded = self.rng() < self.settings.payment_success_rate
            payment = Payment(
                order_id=order_id,
                payment_id=uuid.uuid4(),
                status=PaymentStatus.SUCCEEDED if succeeded else PaymentStatus.FAILED,
                amount=amount,
                currency=currency,
                reason=None if succeeded else "card_declined (simulated)",
                event_published=False,
            )
            session.add(payment)
            try:
                await session.commit()
            except IntegrityError:
                # Another worker inserted this order's payment first: use theirs.
                await session.rollback()
                winner = await session.get(Payment, order_id)
                if winner is None:
                    raise
                return winner
            logger.info("order %s payment %s %s %s %s", order_id, payment.payment_id, payment.status.value, amount, currency)
            return payment

    async def _publish(self, payment: Payment) -> None:
        detail_type = "PaymentSucceeded" if payment.status is PaymentStatus.SUCCEEDED else "PaymentFailed"
        detail = {
            "order_id": str(payment.order_id),
            "payment_id": str(payment.payment_id),
            "amount": str(payment.amount),
            "currency": payment.currency,
            "reason": payment.reason,
        }
        event_id = await put_event(
            self.events,
            bus=self.settings.event_bus_name,
            source=self.settings.event_source,
            detail_type=detail_type,
            detail=detail,
        )
        async with self.sessions() as session:
            row = await session.get(Payment, payment.order_id)
            row.event_published = True
            await session.commit()
        payment.event_published = True
        logger.info("published %s for order %s (event %s)", detail_type, payment.order_id, event_id)
