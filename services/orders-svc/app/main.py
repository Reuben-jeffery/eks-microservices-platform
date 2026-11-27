import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.config import Settings, get_settings
from app.connections import SecretFetcher, resolve_database_url, resolve_redis_url, secrets_manager_fetcher
from app.db import create_schema, make_engine, make_session_factory
from app.events import AwsClients, OrderStatusConsumer, cache_key, make_aws_clients
from app.models import Order, OrderStatus
from app.outbox import OutboxRelay, order_created_event
from app.schemas import OrderCreate, OrderRead

logger = logging.getLogger("orders-svc")

RedisFactory = Callable[[Settings], Redis]
AwsFactory = Callable[[Settings], AwsClients]

__all__ = ["cache_key", "create_app"]


def default_redis_factory(settings: Settings) -> Redis:
    # Keep the client's own timeouts below the readiness timeout, so during a
    # Redis outage the client gives up first (readyz ~1s, cache-miss reads ~2s
    # instead of hanging for the full readiness budget).
    # Known, harmless noise: if the Redis *hostname* stops resolving (e.g. the
    # container is stopped), asyncio may log "Future exception was never
    # retrieved ... gaierror" because a timed-out connect leaves its
    # getaddrinfo lookup running. Requests are still answered correctly.
    client_timeout = min(1.0, settings.readiness_timeout_seconds / 2)
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=client_timeout,
        socket_connect_timeout=client_timeout,
    )


def resolve_connection_settings(cfg: Settings, fetch: SecretFetcher | None = None) -> Settings:
    """Apply TLS toggles and fill credentials from Secrets Manager (if configured).
    Blocking (boto3): call via asyncio.to_thread. Never logs the URLs."""
    if cfg.database_secret_arn or cfg.redis_auth_secret_arn:
        fetch = fetch or secrets_manager_fetcher(cfg.aws_region, cfg.aws_endpoint_url)
    return cfg.model_copy(update={
        "database_url": resolve_database_url(cfg.database_url, cfg.database_secret_arn, fetch),  # type: ignore[arg-type]
        "redis_url": resolve_redis_url(
            cfg.redis_url, tls=cfg.redis_tls, secret_arn=cfg.redis_auth_secret_arn, fetch=fetch  # type: ignore[arg-type]
        ),
    })


def create_app(
    settings: Settings | None = None,
    redis_factory: RedisFactory | None = None,
    aws_factory: AwsFactory | None = None,
    secret_fetcher: SecretFetcher | None = None,
) -> FastAPI:
    """App factory. Production runs `uvicorn --factory app.main:create_app`;
    tests pass their own settings, a fake Redis and moto-backed AWS clients."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        logging.basicConfig(level=cfg.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
        cfg = await asyncio.to_thread(resolve_connection_settings, cfg, secret_fetcher)
        logger.info(
            "connections: postgres ssl=%s%s, redis tls=%s%s", cfg.db_ssl_mode,
            " (credentials from Secrets Manager)" if cfg.database_secret_arn else "",
            cfg.redis_tls or cfg.redis_url.startswith("rediss://"),
            " (AUTH token from Secrets Manager)" if cfg.redis_auth_secret_arn else "",
        )
        engine = make_engine(cfg)
        if cfg.db_auto_create_schema:  # tests only; Alembic owns the real schema
            await create_schema(engine)
        app.state.settings = cfg
        app.state.engine = engine
        app.state.sessions = make_session_factory(engine)
        app.state.redis = (redis_factory or default_redis_factory)(cfg)

        aws = (aws_factory or make_aws_clients)(cfg)
        status_q = (await asyncio.to_thread(aws.sqs.get_queue_url, QueueName=cfg.orders_status_queue_name))["QueueUrl"]
        app.state.aws = aws
        app.state.consumer = OrderStatusConsumer(
            sqs=aws.sqs, queue_url=status_q, sessions=app.state.sessions, redis=app.state.redis, settings=cfg
        )
        app.state.relay = OutboxRelay(events=aws.events, sessions=app.state.sessions, settings=cfg)

        stop = asyncio.Event()
        tasks: list[asyncio.Task] = []
        if cfg.consumer_enabled:
            tasks.append(asyncio.create_task(app.state.consumer.run(stop), name="orders-status-consumer"))
        if cfg.outbox_relay_enabled:
            tasks.append(asyncio.create_task(app.state.relay.run(stop), name="outbox-relay"))
        logger.info(
            "orders-svc %s started (status consumer %s, outbox relay %s)", __version__,
            "on" if cfg.consumer_enabled else "off", "on" if cfg.outbox_relay_enabled else "off",
        )
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await app.state.redis.aclose()
            await engine.dispose()

    app = FastAPI(title="orders-svc", version=__version__, lifespan=lifespan)

    async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
        async with request.app.state.sessions() as session:
            yield session

    # ---------------------------------------------------------------- probes

    @app.get("/healthz", tags=["probes"])
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up and serving. No dependency checks, so a
        DB or Redis outage never causes restarts."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["probes"])
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: only route traffic here if Postgres and Redis both answer."""
        timeout = request.app.state.settings.readiness_timeout_seconds

        async def check_db() -> None:
            async with request.app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        async def check_redis() -> None:
            if not await request.app.state.redis.ping():
                raise RuntimeError("PING returned false")

        checks: dict[str, str] = {}
        for name, check in (("database", check_db), ("redis", check_redis)):
            try:
                await asyncio.wait_for(check(), timeout=timeout)
                checks[name] = "ok"
            except Exception as exc:  # noqa: BLE001 - report any failure as not ready
                logger.warning("readiness check %s failed: %r", name, exc)
                checks[name] = f"error: {type(exc).__name__}"

        ready = all(v == "ok" for v in checks.values())
        return JSONResponse(
            status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ready" if ready else "not ready", "checks": checks},
        )

    # ---------------------------------------------------------------- orders

    @app.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED, tags=["orders"])
    async def create_order(payload: OrderCreate, session: AsyncSession = Depends(get_session)) -> Order:
        total = sum((item.unit_price * item.quantity for item in payload.items), Decimal("0"))
        order = Order(
            id=uuid.uuid4(),  # assigned up front so the outbox payload can reference it
            customer_id=payload.customer_id,
            items=[item.model_dump(mode="json") for item in payload.items],
            total=total.quantize(Decimal("0.01")),
            currency=payload.currency,
            status=OrderStatus.PENDING,
        )
        # Order + OrderCreated outbox row in ONE transaction: both commit or
        # neither does. EventBridge is never called on the request path; the
        # outbox relay publishes the row asynchronously.
        outbox_row = order_created_event(order)
        session.add_all([order, outbox_row])
        await session.commit()
        await session.refresh(order)
        logger.info(
            "order created id=%s customer=%s total=%s (outbox %s)", order.id, order.customer_id, order.total, outbox_row.id
        )
        return order

    @app.get("/orders/{order_id}", response_model=OrderRead, tags=["orders"])
    async def get_order(
        order_id: uuid.UUID, request: Request, response: Response, session: AsyncSession = Depends(get_session)
    ) -> OrderRead:
        redis: Redis = request.app.state.redis
        key = cache_key(order_id)

        # Cache-aside. Redis problems degrade to a DB read instead of failing.
        try:
            cached = await redis.get(key)
        except RedisError as exc:
            logger.warning("cache read failed for %s: %r", key, exc)
            cached = None
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return OrderRead.model_validate_json(cached)

        order = await session.get(Order, order_id)
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="order not found")

        body = OrderRead.model_validate(order)
        try:
            await redis.set(key, body.model_dump_json(), ex=request.app.state.settings.cache_ttl_seconds)
        except RedisError as exc:
            logger.warning("cache write failed for %s: %r", key, exc)
        response.headers["X-Cache"] = "MISS"
        return body

    return app
