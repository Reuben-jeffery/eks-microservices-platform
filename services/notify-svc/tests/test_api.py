import json
import logging

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.config import Settings
from app.logging_json import JsonFormatter


def test_healthz(client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_ok(client) -> None:
    resp = client.get("/readyz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "checks": {"redis": "ok", "queue": "ok"}}


def test_readyz_503_when_redis_down(client, fake_redis, monkeypatch) -> None:
    async def down():
        raise RedisConnectionError("redis unavailable")

    monkeypatch.setattr(fake_redis, "ping", down)

    resp = client.get("/readyz")

    assert resp.status_code == 503
    assert resp.json()["checks"] == {"redis": "error: ConnectionError", "queue": "ok"}


def test_readyz_503_when_queue_missing(client, aws) -> None:
    aws.sqs.delete_queue(QueueUrl=aws.notify_q)

    resp = client.get("/readyz")

    assert resp.status_code == 503
    assert resp.json()["checks"]["queue"].startswith("error:")


def test_json_formatter_emits_extra_fields() -> None:
    record = logging.LogRecord("notify-svc.notifications", logging.INFO, __file__, 1, "Order %s confirmed", ("abc",), None)
    record.order_id, record.event_id = "abc", "evt-1"

    out = json.loads(JsonFormatter().format(record))

    assert out["message"] == "Order abc confirmed"
    assert out["level"] == "INFO" and out["logger"] == "notify-svc.notifications"
    assert out["order_id"] == "abc" and out["event_id"] == "evt-1"
    assert out["ts"].endswith("Z")

    record.color_message = "\x1b[36mabc\x1b[0m"  # uvicorn adds this; not useful in JSON
    assert "color_message" not in json.loads(JsonFormatter().format(record))


def test_settings_fail_fast_without_redis_url(monkeypatch) -> None:
    monkeypatch.delenv("REDIS_URL", raising=False)

    with pytest.raises(ValidationError) as exc:
        Settings()

    assert {e["loc"][0] for e in exc.value.errors()} == {"redis_url"}


def test_settings_defaults(monkeypatch) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379/1")
    monkeypatch.setenv("VISIBILITY_TIMEOUT_SECONDS", "45")

    s = Settings()

    assert s.notify_queue_name == "notify-q"
    assert s.dedupe_ttl_seconds == 86_400
    assert s.claim_ttl_seconds == 45  # follows the visibility timeout


def test_uvicorn_log_config_is_json_and_setup_is_idempotent(monkeypatch) -> None:
    import logging.config
    from pathlib import Path

    from app.logging_json import setup_logging

    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])  # restored afterwards
    logging.config.dictConfig(json.loads((Path(__file__).parents[1] / "app" / "log_config.json").read_text()))
    setup_logging("INFO")
    setup_logging("INFO")

    json_handlers = [h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]
    assert len(json_handlers) == 1  # no duplicate lines
    assert logging.getLogger("uvicorn.error").propagate and not logging.getLogger("uvicorn.error").handlers
