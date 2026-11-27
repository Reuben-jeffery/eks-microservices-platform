import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import boto3
from botocore.config import Config
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app import __version__
from app.config import Settings, get_settings
from app.connections import SecretFetcher, resolve_redis_url, secrets_manager_fetcher
from app.logging_json import setup_logging
from app.notifier import Notifier

logger = logging.getLogger("notify-svc")

RedisFactory = Callable[[Settings], Redis]
SqsFactory = Callable[[Settings], Any]


def default_redis_factory(settings: Settings) -> Redis:
    # Client timeouts below the readiness timeout, so an outage fails fast.
    t = min(1.0, settings.readiness_timeout_seconds / 2)
    return Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=t, socket_connect_timeout=t)


def default_sqs_factory(settings: Settings) -> Any:
    """endpoint_url from AWS_ENDPOINT_URL (LocalStack locally, unset in AWS).
    boto3 is synchronous: every call goes through asyncio.to_thread."""
    cfg = Config(
        region_name=settings.aws_region,
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=2,
        read_timeout=settings.poll_wait_seconds + 5,  # must exceed the long-poll wait
    )
    return boto3.client("sqs", endpoint_url=settings.aws_endpoint_url, config=cfg)


def resolve_connection_settings(cfg: Settings, fetch: SecretFetcher | None = None) -> Settings:
    """Apply REDIS_TLS and the AUTH token from Secrets Manager (if configured).
    Blocking (boto3): call via asyncio.to_thread. Never logs the URL."""
    if cfg.redis_auth_secret_arn:
        fetch = fetch or secrets_manager_fetcher(cfg.aws_region, cfg.aws_endpoint_url)
    url = resolve_redis_url(cfg.redis_url, tls=cfg.redis_tls, secret_arn=cfg.redis_auth_secret_arn, fetch=fetch)
    return cfg.model_copy(update={"redis_url": url})


def create_app(
    settings: Settings | None = None,
    redis_factory: RedisFactory | None = None,
    sqs_factory: SqsFactory | None = None,
    secret_fetcher: SecretFetcher | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        setup_logging(cfg.log_level)
        cfg = await asyncio.to_thread(resolve_connection_settings, cfg, secret_fetcher)
        logger.info("connections: redis tls=%s%s", cfg.redis_url.startswith("rediss://"),
                    " (AUTH token from Secrets Manager)" if cfg.redis_auth_secret_arn else "",
                    extra={"event": "connections"})
        redis = (redis_factory or default_redis_factory)(cfg)
        sqs = (sqs_factory or default_sqs_factory)(cfg)
        queue_url = (await asyncio.to_thread(sqs.get_queue_url, QueueName=cfg.notify_queue_name))["QueueUrl"]
        notifier = Notifier(sqs=sqs, queue_url=queue_url, redis=redis, settings=cfg)
        app.state.settings, app.state.redis, app.state.sqs = cfg, redis, sqs
        app.state.queue_url, app.state.notifier = queue_url, notifier

        stop = asyncio.Event()
        task = asyncio.create_task(notifier.run(stop), name="notify-consumer") if cfg.consumer_enabled else None
        logger.info("notify-svc %s started (consumer %s)", __version__, "on" if task else "off",
                    extra={"event": "startup", "version": __version__})
        try:
            yield
        finally:
            stop.set()
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await redis.aclose()

    app = FastAPI(title="notify-svc", version=__version__, lifespan=lifespan)

    @app.get("/healthz", tags=["probes"])
    async def healthz() -> dict[str, str]:
        """Liveness: process only, no dependency checks."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["probes"])
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: Redis (dedupe store) and the notify queue."""
        st = request.app.state
        timeout = st.settings.readiness_timeout_seconds

        async def check_redis() -> None:
            if not await st.redis.ping():
                raise RuntimeError("PING returned false")

        async def check_queue() -> None:
            await asyncio.to_thread(st.sqs.get_queue_attributes, QueueUrl=st.queue_url, AttributeNames=["QueueArn"])

        checks: dict[str, str] = {}
        for name, check in (("redis", check_redis), ("queue", check_queue)):
            try:
                await asyncio.wait_for(check(), timeout=timeout)
                checks[name] = "ok"
            except Exception as exc:  # noqa: BLE001
                logger.warning("readiness check %s failed: %r", name, exc, extra={"event": "readiness_failed"})
                checks[name] = f"error: {type(exc).__name__}"
        ready = all(v == "ok" for v in checks.values())
        return JSONResponse(
            status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ready" if ready else "not ready", "checks": checks},
        )

    return app
