"""Transactional outbox: event construction + the relay that publishes it.

Write path (POST /orders): the order row and its OrderCreated outbox row are
inserted in ONE transaction, so either both exist or neither does. Nothing is
sent to EventBridge on the request path.

Relay (background task, every outbox_poll_interval_seconds):
    BEGIN
      SELECT ... FROM outbox_events WHERE published_at IS NULL
      ORDER BY created_at LIMIT 10 FOR UPDATE SKIP LOCKED
      PutEvents (one call, up to 10 entries)
      UPDATE published_at = now() for entries EventBridge accepted
    COMMIT
SKIP LOCKED lets several relays (replicas) run without publishing the same
row twice concurrently. Delivery is at-least-once: a crash after PutEvents but
before COMMIT re-sends those events, which downstream consumers tolerate
(payments-svc is idempotent by order_id; the status update is conditional).
"""

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import Order, OutboxEvent

logger = logging.getLogger("orders-svc.outbox")


def order_created_event(order: Order) -> OutboxEvent:
    """The OrderCreated outbox row for a new order (same transaction as the order)."""
    return OutboxEvent(
        aggregate_id=order.id,
        event_type="OrderCreated",
        payload={
            "order_id": str(order.id),
            "customer_id": order.customer_id,
            "total": str(order.total),
            "currency": order.currency,
        },
    )


class OutboxRelay:
    def __init__(self, *, events: Any, sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self.events, self.sessions, self.settings = events, sessions, settings

    async def run(self, stop: asyncio.Event) -> None:
        logger.info(
            "outbox relay started (batch %d, every %.1fs)",
            self.settings.outbox_batch_size, self.settings.outbox_poll_interval_seconds,
        )
        interval = self.settings.outbox_poll_interval_seconds
        delay = interval
        while not stop.is_set():
            try:
                published = await self.poll_once()
                delay = interval
                if published >= self.settings.outbox_batch_size:
                    continue  # backlog: drain without waiting
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep relaying after transient failures
                logger.warning("outbox publish failed, rows stay unpublished: %r (next try in %.0fs)", exc, delay)
                delay = min(delay * 2, self.settings.outbox_max_backoff_seconds)
            await asyncio.sleep(delay)

    async def poll_once(self) -> int:
        """Publish one batch. Returns how many rows were marked published.
        Raises if PutEvents itself fails (the transaction rolls back and the
        rows remain unpublished for the next attempt)."""
        async with self.sessions() as session, session.begin():
            rows = (
                await session.scalars(
                    select(OutboxEvent)
                    .where(OutboxEvent.published_at.is_(None))
                    .order_by(OutboxEvent.created_at)
                    .limit(self.settings.outbox_batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not rows:
                return 0

            entries = [
                {
                    "EventBusName": self.settings.event_bus_name,
                    "Source": self.settings.event_source,
                    "DetailType": row.event_type,
                    "Detail": json.dumps(row.payload),
                }
                for row in rows
            ]
            resp = await asyncio.to_thread(self.events.put_events, Entries=entries)

            now = datetime.now(UTC)
            published = 0
            for row, result in zip(rows, resp["Entries"], strict=True):
                if result.get("EventId"):
                    row.published_at = now
                    published += 1
                    logger.info(
                        "published %s for %s (outbox %s, event %s)",
                        row.event_type, row.aggregate_id, row.id, result["EventId"],
                    )
                else:
                    logger.warning(
                        "EventBridge rejected outbox %s (%s): %s %s; will retry",
                        row.id, row.event_type, result.get("ErrorCode"), result.get("ErrorMessage"),
                    )
            # session.begin() commits here: published_at for accepted entries, locks released.
            return published
