# notify-svc

Sends order notifications from payment results. It's built with **FastAPI** on Python 3.12, uses **SQS** (`notify-q`) as input, and keeps an idempotency store in **Redis**.

| Event (from `payments-svc` via `orders-bus` → `notify-q`) | Notification |
|---|---|
| `PaymentSucceeded` | `Order {order_id} confirmed` (INFO) |
| `PaymentFailed` | `Order {order_id} payment failed` (WARNING, includes `reason`) |

For now the "channel" is a structured log line, written by `app.notifier.log_notification`. Replacing it with SES or SNS later doesn't change the idempotency logic.

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Liveness: process only, no dependency checks |
| `GET /readyz` | Readiness: Redis `PING` and `GetQueueAttributes` on `notify-q`, each with a timeout. Returns **503** with per-check detail if either fails |

## Idempotency (one notification per event)

SQS and EventBridge deliver **at least once**, so the same event can arrive more than once. Each one is keyed by the EventBridge event `id`:

```
1. SET notify:v1:event:<id> processing NX EX <claim ttl = visibility timeout>
     key exists, value "done"       -> duplicate: log duplicate_skipped, delete the message
     key exists, value "processing" -> another replica is sending: leave the message
2. send the notification            -> on failure: DEL the claim, keep the message (retry, then DLQ)
3. SET notify:v1:event:<id> done EX 86400  (24 h dedupe window)
4. DeleteMessage                    -> only after 1-3 succeeded
```

- **Redis down:** nothing is sent, because the service can't prove the event isn't a duplicate. The message stays on the queue and is retried.
- **Delete fails after sending:** the message is redelivered and recognised as `done`, so no second notification goes out.
- **Malformed messages** (bad JSON, unexpected `detail-type`, missing `id` or `order_id`) are left on the queue and go to `notify-q-dlq` after 3 receives.
- **Remaining gap (at-least-once):** a crash between sending and step 3 lets the claim expire, and the next delivery sends again. Closing that gap needs an idempotent channel, such as provider-side dedupe keys.
- **Scope:** dedupe is per **event**, not per order. If `payments-svc` published a second, distinct event for the same order, that would be a new notification.

## Structured logs

Every line on stdout is a single JSON object. Fields passed with `extra=` become top-level keys:

```json
{"ts": "2026-11-27T08:40:01.123Z", "level": "INFO", "logger": "notify-svc.notifications",
 "message": "Order 3f0c… confirmed", "event": "notification_sent", "order_id": "3f0c…",
 "event_id": "9b1e…", "detail_type": "PaymentSucceeded", "reason": null,
 "message_id": "…", "receive_count": "1"}
```

The `event` field takes these values: `notification_sent`, `duplicate_skipped`, `in_flight`, `retry`, `poison`, `delete_failed`, `startup`, `readiness_failed`.

To list notifications locally:

```bash
docker compose logs --no-log-prefix notify-svc | jq -c 'select(.event=="notification_sent") | {message, order_id}'
```

## Configuration (environment variables)

| Variable | Required | Default |
|---|---|---|
| `REDIS_URL` | yes | e.g. `redis://:pass@host:6379/1` |
| `REDIS_TLS` | no | `false`. `true` switches `REDIS_URL` to `rediss://` (also implied by a `rediss://` URL) |
| `REDIS_AUTH_SECRET_ARN` | no | unset. Secrets Manager secret `{"auth_token"}`; becomes the Redis password |
| `AWS_ENDPOINT_URL` | no | unset (real AWS); `http://localstack:4566` locally |
| `AWS_REGION` / `NOTIFY_QUEUE_NAME` | no | `us-east-1` / `notify-q` |
| `CONSUMER_ENABLED`, `POLL_WAIT_SECONDS`, `POLL_MAX_MESSAGES`, `VISIBILITY_TIMEOUT_SECONDS` | no | `true`, `10`, `10`, `30` |
| `DEDUPE_TTL_SECONDS` | no | `86400` (24 h) |
| `CLAIM_TTL_SECONDS` | no | equal to `VISIBILITY_TIMEOUT_SECONDS` |
| `READINESS_TIMEOUT_SECONDS`, `LOG_LEVEL` | no | `2.0`, `INFO` |

If `REDIS_URL` is missing, the service fails at startup. TLS and the Secrets Manager token are off by default (Compose, kind); on AWS set `REDIS_TLS=true` and `REDIS_AUTH_SECRET_ARN`. In compose it uses Redis logical DB **1**, separate from the orders-svc cache in DB 0.

## Tests

The tests run in the Dockerfile's `test` stage on Python 3.12. They use moto (SQS) and fakeredis, so no services are needed:

```bash
docker build --target test -t notify-svc:test .
```

## Image

The image uses the same multi-stage pattern as the other services: `builder` → `test` → `venv` → `runtime`.
- The runtime stage is `python:3.12-slim` plus a virtualenv with runtime dependencies only. It contains no test dependencies and no pip.
- It runs as UID 10001, has a `HEALTHCHECK` on `/healthz`, and compose runs it with a read-only root filesystem and all capabilities dropped.
