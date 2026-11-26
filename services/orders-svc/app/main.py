import asyncio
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
from app.db import create_schema, make_engine, make_session_factory
from app.models import Order, OrderStatus
from app.schemas import OrderCreate, OrderRead

logger = logging.getLogger("orders-svc")

RedisFactory = Callable[[Settings], Redis]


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


def cache_key(order_id: uuid.UUID) -> str:
    return f"orders:v1:{order_id}"


def create_app(settings: Settings | None = None, redis_factory: RedisFactory | None = None) -> FastAPI:
    """App factory. Production runs `uvicorn --factory app.main:create_app`;
    tests pass their own settings and a fake Redis."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        logging.basicConfig(level=cfg.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
        engine = make_engine(cfg)
        await create_schema(engine)
        app.state.settings = cfg
        app.state.engine = engine
        app.state.sessions = make_session_factory(engine)
        app.state.redis = (redis_factory or default_redis_factory)(cfg)
        logger.info("orders-svc %s started", __version__)
        try:
            yield
        finally:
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
            customer_id=payload.customer_id,
            items=[item.model_dump(mode="json") for item in payload.items],
            total=total.quantize(Decimal("0.01")),
            currency=payload.currency,
            status=OrderStatus.PENDING,
        )
        session.add(order)
        await session.commit()
        await session.refresh(order)
        logger.info("order created id=%s customer=%s total=%s", order.id, order.customer_id, order.total)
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
