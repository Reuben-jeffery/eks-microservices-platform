import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from app import __version__
from app.aws import AwsClients, make_aws_clients, resolve_queue_url
from app.config import Settings, get_settings
from app.connections import SecretFetcher, resolve_database_url, secrets_manager_fetcher
from app.db import create_schema, make_engine, make_session_factory
from app.models import Payment, PaymentStatus
from app.processor import PaymentProcessor

logger = logging.getLogger("payments-svc")

AwsFactory = Callable[[Settings], AwsClients]


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: uuid.UUID
    payment_id: uuid.UUID
    status: PaymentStatus
    amount: str
    currency: str
    reason: str | None
    event_published: bool


def resolve_connection_settings(cfg: Settings, fetch: SecretFetcher | None = None) -> Settings:
    """Fill DATABASE_URL credentials from Secrets Manager if DATABASE_SECRET_ARN is set.
    Blocking (boto3): call via asyncio.to_thread. Never logs the URL."""
    if not cfg.database_secret_arn:
        return cfg
    fetch = fetch or secrets_manager_fetcher(cfg.aws_region, cfg.aws_endpoint_url)
    return cfg.model_copy(update={"database_url": resolve_database_url(cfg.database_url, cfg.database_secret_arn, fetch)})


def create_app(
    settings: Settings | None = None,
    aws_factory: AwsFactory | None = None,
    rng: Callable[[], float] | None = None,
    secret_fetcher: SecretFetcher | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        logging.basicConfig(level=cfg.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
        cfg = await asyncio.to_thread(resolve_connection_settings, cfg, secret_fetcher)
        logger.info("connections: postgres ssl=%s%s", cfg.db_ssl_mode,
                    " (credentials from Secrets Manager)" if cfg.database_secret_arn else "")
        engine = make_engine(cfg)
        await create_schema(engine)
        sessions = make_session_factory(engine)
        aws = (aws_factory or make_aws_clients)(cfg)
        queue_url = await resolve_queue_url(aws.sqs, cfg.payments_queue_name)

        processor_kwargs = {"rng": rng} if rng else {}
        processor = PaymentProcessor(
            sqs=aws.sqs, events=aws.events, queue_url=queue_url, sessions=sessions, settings=cfg, **processor_kwargs
        )
        app.state.settings, app.state.engine, app.state.sessions = cfg, engine, sessions
        app.state.aws, app.state.queue_url, app.state.processor = aws, queue_url, processor

        stop = asyncio.Event()
        task = asyncio.create_task(processor.run(stop), name="payments-consumer") if cfg.consumer_enabled else None
        logger.info(
            "payments-svc %s started (success rate %.0f%%, consumer %s)",
            __version__, cfg.payment_success_rate * 100, "on" if task else "off",
        )
        try:
            yield
        finally:
            stop.set()
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await engine.dispose()

    app = FastAPI(title="payments-svc", version=__version__, lifespan=lifespan)

    @app.get("/healthz", tags=["probes"])
    async def healthz() -> dict[str, str]:
        """Liveness: process only."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["probes"])
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: payments DB, the payments queue and the event bus."""
        st = request.app.state
        timeout = st.settings.readiness_timeout_seconds

        async def check_db() -> None:
            async with st.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        async def check_queue() -> None:
            await asyncio.to_thread(st.aws.sqs.get_queue_attributes, QueueUrl=st.queue_url, AttributeNames=["QueueArn"])

        async def check_bus() -> None:
            await asyncio.to_thread(st.aws.events.describe_event_bus, Name=st.settings.event_bus_name)

        checks: dict[str, str] = {}
        for name, check in (("database", check_db), ("queue", check_queue), ("event_bus", check_bus)):
            try:
                await asyncio.wait_for(check(), timeout=timeout)
                checks[name] = "ok"
            except Exception as exc:  # noqa: BLE001
                logger.warning("readiness check %s failed: %r", name, exc)
                checks[name] = f"error: {type(exc).__name__}"
        ready = all(v == "ok" for v in checks.values())
        return JSONResponse(
            status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ready" if ready else "not ready", "checks": checks},
        )

    @app.get("/payments/{order_id}", response_model=PaymentRead, tags=["payments"])
    async def get_payment(order_id: uuid.UUID, request: Request) -> PaymentRead:
        async with request.app.state.sessions() as session:
            payment = await session.get(Payment, order_id)
        if payment is None:
            raise HTTPException(status_code=404, detail="payment not found")
        return PaymentRead(
            order_id=payment.order_id, payment_id=payment.payment_id, status=payment.status,
            amount=str(payment.amount), currency=payment.currency, reason=payment.reason,
            event_published=payment.event_published,
        )

    return app
