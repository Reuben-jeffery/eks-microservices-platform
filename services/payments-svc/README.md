# payments-svc

Consumes `OrderCreated` from SQS `payments-q`, simulates a payment, and publishes `PaymentSucceeded` or `PaymentFailed` to the EventBridge bus `orders-bus`.

Built with FastAPI, Python 3.12, SQLAlchemy 2.0 async on Postgres (its own `payments` database), and boto3.

```
orders-bus --OrderCreated--> payments-q --> payments-svc --PaymentSucceeded|PaymentFailed--> orders-bus
```

## Processing (idempotent by `order_id`)

1. Long-poll `payments-q` (20 s max wait, 30 s visibility timeout).
2. Look up `payments.order_id`, which is the **primary key**. If there's no row, simulate the charge and INSERT it. A concurrent duplicate fails on the primary key and reuses the winner's row.
3. If the row isn't `event_published`, publish the result event and set `event_published = true`.
4. **Delete the SQS message only after steps 2–3 succeed.**

What happens when things go wrong:

| Case | Behaviour |
|---|---|
| Duplicate delivery | Logged as "already processed". No new charge, no new event; the message is deleted |
| Crash after the charge, before publishing | On redelivery, the stored row is found and the event is published. The payment isn't simulated again |
| Bad JSON, missing fields, wrong `detail-type` | Never deleted. SQS moves it to `payments-q-dlq` after `maxReceiveCount` 3 |

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Liveness |
| `GET /readyz` | DB `SELECT 1`, `GetQueueAttributes` on `payments-q`, `DescribeEventBus` on `orders-bus`. Returns **503** with per-check detail if any fails |
| `GET /payments/{order_id}` | The stored payment (for debugging and demos) |

## Configuration (environment variables)

| Variable | Default |
|---|---|
| `DATABASE_URL` | **required** |
| `AWS_ENDPOINT_URL` | unset (real AWS); `http://localstack:4566` locally |
| `AWS_REGION` | `us-east-1` |
| `EVENT_BUS_NAME` / `PAYMENTS_QUEUE_NAME` | `orders-bus` / `payments-q` |
| `PAYMENT_SUCCESS_RATE` | `0.9` (0–1) |
| `PAYMENT_PROCESSING_DELAY_SECONDS` | `0` (compose sets `2` so you can watch `PENDING`) |
| `POLL_WAIT_SECONDS`, `POLL_MAX_MESSAGES`, `VISIBILITY_TIMEOUT_SECONDS` | `10`, `10`, `30` |
| `CONSUMER_ENABLED` | `true` |
| `DB_SSL_MODE` / `DB_SSL_ROOT_CERT` | `disable`. `require` = TLS; `verify-full` also checks the cert |
| `DATABASE_SECRET_ARN` | unset. Secrets Manager secret `{"username","password"}`; fills the credentials in `DATABASE_URL` |

## Database bootstrap (`python -m app.bootstrap_db`)

Run by the Helm pre-install/pre-upgrade hook Job before the app starts. It is idempotent, so it runs safely on every install and upgrade:

1. **Role:** creates the role named in `DATABASE_URL` (`LOGIN`, with that password) if missing; otherwise re-syncs its password.
2. **Membership:** `GRANT <role> TO CURRENT_USER` if needed. RDS's master user is not a superuser and must be able to `SET ROLE` to the database owner.
3. **Database:** `CREATE DATABASE <db> OWNER <role>` if missing, then `REVOKE ALL ... FROM PUBLIC`. An existing database is left as it is.

Postgres itself quotes every identifier and the password (`format('%I')`, `format('%L')`), and the password is never logged.

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | the app's URL: what to create (role, password, database) |
| `BOOTSTRAP_ADMIN_URL` | admin URL to a maintenance DB, e.g. `.../postgres` |
| `BOOTSTRAP_ADMIN_SECRET_ARN` | optional: RDS master secret; fills the admin credentials (AWS) |
| `BOOTSTRAP_CONNECT_ATTEMPTS` | `10` (the database may still be starting) |

## Tests

```bash
docker build --target test -t payments-svc:test .
```

30 tests use moto (SQS + EventBridge, including real rule → queue delivery) and SQLite. They cover:
- success and failure paths, and the configurable success rate
- duplicate delivery: charged once, published once
- publish failure: the message is kept, and the retry reuses the same `payment_id`
- poison messages
- readiness
- the database bootstrap: fresh run, re-run idempotency, admin = target role, foreign-owned database, password quoting, retry plus secret-based admin credentials
- TLS mode reaches the engine; credentials from Secrets Manager
- schema creation takes a Postgres advisory lock, so replicas starting together don't race on `CREATE TABLE` (seen on kind with 2 replicas)

The image follows the same multi-stage pattern as `orders-svc` (no test dependencies, no pip, UID 10001, HEALTHCHECK).
