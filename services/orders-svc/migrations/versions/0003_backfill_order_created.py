"""Backfill OrderCreated outbox rows for PENDING orders that have none.

Orders created before the outbox existed were published directly to
EventBridge, or (for the very first ones, created before events existed)
never published at all, so they sit in PENDING forever. This gives every
PENDING order without an OrderCreated outbox row one, which the relay then
publishes.

Re-publishing an order that *was* published and is mid-payment is safe:
payments-svc is idempotent by order_id, and orders-svc only moves orders out
of PENDING once.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    result = op.get_bind().execute(
        sa.text(
            """
            INSERT INTO outbox_events (id, aggregate_id, event_type, payload, created_at)
            SELECT gen_random_uuid(),
                   o.id,
                   'OrderCreated',
                   jsonb_build_object(
                       'order_id', o.id::text,
                       'customer_id', o.customer_id,
                       'total', o.total::text,
                       'currency', o.currency
                   ),
                   now()
            FROM orders o
            WHERE o.status = 'PENDING'
              AND NOT EXISTS (
                  SELECT 1 FROM outbox_events e
                  WHERE e.aggregate_id = o.id AND e.event_type = 'OrderCreated'
              )
            """
        )
    )
    print(f"backfilled {result.rowcount} OrderCreated outbox row(s) for PENDING orders")


def downgrade() -> None:
    # Data migration: the rows are harmless once published; nothing to undo.
    pass
