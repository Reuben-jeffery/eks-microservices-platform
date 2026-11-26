# orders-svc

Order intake API: **FastAPI** on Python 3.12, **Postgres** via SQLAlchemy 2.0 async (asyncpg), and a **Redis** read cache.

| Endpoint | Purpose |
|---|---|
| `POST /orders` | Validates the payload (Pydantic), computes `total`, stores the order with `status: PENDING`. Returns **201** |
| `GET /orders/{id}` | Cache-aside read: Redis `orders:v1:<id>` with a **60 s TTL**. `X-Cache: HIT/MISS`. Returns **404** for unknown IDs, **422** for non-UUIDs. Falls back to Postgres if Redis is down |
| `GET /healthz` | Liveness: process only, no dependency checks |
| `GET /readyz` | Readiness: `SELECT 1` + Redis `PING`, each with a timeout. **503** with per-check detail if either fails |

Example request:

```json
POST /orders
{
  "customer_id": "cust-123",
  "currency": "USD",
  "items": [{"sku": "SKU-1", "quantity": 2, "unit_price": "12.50"}]
}
```

## Events

- **Publishes** `OrderCreated` (`source: orders-svc`) to EventBridge bus `orders-bus` after the order is committed. If publishing fails, it's logged and the order is still saved (201); a transactional outbox is the next step.
- **Consumes** `orders-status-q`, which receives `PaymentSucceeded` and `PaymentFailed`, in a background task:
  1. `UPDATE … SET status = PAID|FAILED WHERE id = :id AND status = 'PENDING'`. Because the update is conditional, duplicates and late conflicting events are no-ops.
  2. Delete the Redis key `orders:v1:<id>` so the next GET shows the new status.
  3. Delete the message. Unknown orders and malformed messages are left on the queue, and go to `orders-status-q-dlq` after 3 receives.

Status values: `PENDING → PAID | FAILED` (plus `CANCELLED`, reserved).

## Configuration (environment variables)

| Variable | Required | Default |
|---|---|---|
| `DATABASE_URL` | yes | e.g. `postgresql+asyncpg://user:pass@host:5432/db` |
| `REDIS_URL` | yes | e.g. `redis://:pass@host:6379/0` |
| `CACHE_TTL_SECONDS` | no | `60` |
| `READINESS_TIMEOUT_SECONDS` | no | `2.0` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | no | `5` / `5` |
| `LOG_LEVEL` | no | `INFO` |
| `AWS_ENDPOINT_URL` | no | unset (real AWS); `http://localstack:4566` locally |
| `AWS_REGION` / `EVENT_BUS_NAME` / `ORDERS_STATUS_QUEUE_NAME` | no | `us-east-1` / `orders-bus` / `orders-status-q` |
| `CONSUMER_ENABLED`, `POLL_WAIT_SECONDS`, `VISIBILITY_TIMEOUT_SECONDS` | no | `true`, `10`, `30` |

If either required variable is missing, the service fails at startup.

## Tests

The 31 tests run in the Dockerfile's `test` stage on Python 3.12. They use SQLite (aiosqlite), fakeredis and moto (SQS + EventBridge), so no services are needed:

```bash
docker build --target test -t orders-svc:test .
```

## Image

Multi-stage build: `builder` → `test` → `venv` → `runtime`.

The runtime stage is `python:3.12-slim` plus a virtualenv with runtime dependencies only. It contains no test dependencies and no pip. It runs as UID 10001 and has a `HEALTHCHECK` on `/healthz`.

## Run locally

Run from the repo root:

```bash
cp .env.example .env          # set real passwords
docker compose up -d --build
curl -s http://127.0.0.1:8000/readyz
```

## Dependencies

Dependencies are pinned in `requirements.txt` and `requirements-dev.txt`. To regenerate them:

```bash
uv pip compile --python-version 3.12 requirements.in -o requirements.txt
uv pip compile --python-version 3.12 requirements-dev.in -o requirements-dev.txt
```

The schema is created on startup with `create_all`. Move to Alembic migrations before the schema changes.
