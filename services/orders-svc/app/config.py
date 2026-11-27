from functools import lru_cache

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (no .env file is read
    inside the container; docker compose / Kubernetes inject the values)."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Required: no defaults, so a missing value fails fast at startup.
    database_url: str = Field(description="SQLAlchemy async URL, e.g. postgresql+asyncpg://user:pass@host:5432/db")
    redis_url: str = Field(description="Redis URL, e.g. redis://:pass@host:6379/0")

    # TLS + Secrets Manager (see app/connections.py). Off by default, so local
    # Compose / kind keep using plain connections with credentials in the URL.
    db_ssl_mode: Literal["disable", "require", "verify-full"] = "disable"
    db_ssl_root_cert: str | None = None
    database_secret_arn: str | None = None
    redis_tls: bool = False
    redis_auth_secret_arn: str | None = None

    cache_ttl_seconds: int = Field(default=60, ge=1)

    # Events (EventBridge out, SQS in). AWS_ENDPOINT_URL points boto3 at
    # LocalStack locally; leave it unset in real AWS.
    aws_endpoint_url: str | None = None
    aws_region: str = "us-east-1"
    event_bus_name: str = "orders-bus"
    event_source: str = "orders-svc"
    orders_status_queue_name: str = "orders-status-q"
    consumer_enabled: bool = True
    poll_wait_seconds: int = Field(default=10, ge=0, le=20)
    poll_max_messages: int = Field(default=10, ge=1, le=10)
    visibility_timeout_seconds: int = Field(default=30, ge=0)

    # Transactional outbox relay
    outbox_relay_enabled: bool = True
    outbox_batch_size: int = Field(default=10, ge=1, le=10)  # PutEvents accepts at most 10 entries
    outbox_poll_interval_seconds: float = Field(default=1.0, gt=0)
    outbox_max_backoff_seconds: float = Field(default=10.0, gt=0)

    # Schema is owned by Alembic (`alembic upgrade head`, run by the
    # orders-migrate one-shot). Only tests / throwaway DBs set this.
    db_auto_create_schema: bool = False
    readiness_timeout_seconds: float = Field(default=2.0, gt=0)
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
