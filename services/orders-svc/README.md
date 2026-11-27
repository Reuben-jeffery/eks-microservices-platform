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

- **Publishes** `OrderCreated` (`source: orders-svc`) to EventBridge bus `orders-bus` through a **transactional outbox**:
  - `POST /orders` inserts the order **and** an `outbox_events` row (`event_type`, JSONB `payload`, `published_at NULL`) in **one transaction**, so either both exist or neither does. The request path never calls EventBridge, so orders keep being accepted during an EventBridge outage.
  - A background **relay** runs every 1 s (`OUTBOX_POLL_INTERVAL_SECONDS`). It runs `SELECT … WHERE published_at IS NULL ORDER BY created_at LIMIT 10 FOR UPDATE SKIP LOCKED`, sends one `PutEvents` call (up to 10 entries), sets `published_at` for the entries EventBridge accepted, and commits.
  - On failure, the rows stay unpublished and the relay backs off up to 10 s.
  - `SKIP LOCKED` lets several replicas relay without double-sending concurrently.
  - Delivery is **at-least-once**: a crash between `PutEvents` and `COMMIT`, or a client retry of a hung call, re-sends the event. Consumers are idempotent.
  - **Replay:** `UPDATE outbox_events SET published_at = NULL WHERE …` re-sends events. This is always safe.
- **Consumes** `orders-status-q`, which receives `PaymentSucceeded` and `PaymentFailed`, in a background task:
  1. `UPDATE … SET status = PAID|FAILED WHERE id = :id AND status = 'PENDING'`. Because the update is conditional, duplicates and late conflicting events are no-ops.
  2. Delete the Redis key `orders:v1:<id>` so the next GET shows the new status.
  3. Delete the message. Unknown orders and malformed messages are left on the queue, and go to `orders-status-q-dlq` after 3 receives.

Status values: `PENDING → PAID | FAILED` (plus `CANCELLED`, reserved).

## Database migrations (Alembic)

The schema is owned by Alembic in `migrations/`. The app no longer creates tables at startup.

```bash
DATABASE_URL=... alembic upgrade head   # compose runs this as the one-shot `orders-migrate` service
```

| Revision | What it does |
|---|---|
| `0001` | Baseline `orders` table. A no-op if it already exists, as it does on databases created by the old `create_all` |
| `0002` | `outbox_events` + a partial index `ix_outbox_events_unpublished … WHERE published_at IS NULL` |
| `0003` | Backfill: an `OrderCreated` outbox row for every `PENDING` order that has none |

`env.py` takes a Postgres advisory lock, so concurrent `alembic upgrade` runs (for example, two Kubernetes Jobs) run one at a time.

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
| `OUTBOX_RELAY_ENABLED`, `OUTBOX_BATCH_SIZE`, `OUTBOX_POLL_INTERVAL_SECONDS`, `OUTBOX_MAX_BACKOFF_SECONDS` | no | `true`, `10`, `1.0`, `10` |
| `DB_AUTO_CREATE_SCHEMA` | no | `false` (tests only; Alembic owns the schema) |
| `DB_SSL_MODE` | no | `disable`. `require` = TLS (asyncpg `ssl="require"`, like libpq `sslmode=require`); `verify-full` also checks the cert against `DB_SSL_ROOT_CERT` |
| `DATABASE_SECRET_ARN` | no | unset. Secrets Manager secret `{"username","password"}` (the RDS-managed one); its credentials replace those in `DATABASE_URL` |
| `REDIS_TLS` | no | `false`. `true` switches `REDIS_URL` to `rediss://` (also implied by a `rediss://` URL) |
| `REDIS_AUTH_SECRET_ARN` | no | unset. Secrets Manager secret `{"auth_token"}`; becomes the Redis password |

If either required variable is missing, the service fails at startup.

TLS and secrets are off by default, so Compose and kind work unchanged. On AWS, set `DB_SSL_MODE=require`, `DATABASE_SECRET_ARN`, `REDIS_TLS=true` and `REDIS_AUTH_SECRET_ARN`; the Pod Identity role allows reading exactly those two secrets. The Alembic migrations (`migrations/env.py`) use the same `DB_SSL_MODE` and `DATABASE_SECRET_ARN`.

## Tests

The 54 tests run in the Dockerfile's `test` stage on Python 3.12. They use SQLite (aiosqlite), fakeredis and moto (SQS + EventBridge), so no services are needed:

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

The schema is managed by Alembic (see "Database migrations").
