from functools import lru_cache

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Required
    database_url: str = Field(description="SQLAlchemy async URL for the payments database")

    # TLS + Secrets Manager (see app/connections.py). Off by default for local runs.
    db_ssl_mode: Literal["disable", "require", "verify-full"] = "disable"
    db_ssl_root_cert: str | None = None
    database_secret_arn: str | None = None  # fills DATABASE_URL credentials from this secret

    # AWS / LocalStack. Leave AWS_ENDPOINT_URL unset to talk to real AWS.
    aws_endpoint_url: str | None = None
    aws_region: str = "us-east-1"
    event_bus_name: str = "orders-bus"
    event_source: str = "payments-svc"
    payments_queue_name: str = "payments-q"

    # Payment simulation
    payment_success_rate: float = Field(default=0.9, ge=0.0, le=1.0)
    payment_processing_delay_seconds: float = Field(default=0.0, ge=0.0)

    # Queue consumer
    consumer_enabled: bool = True
    poll_wait_seconds: int = Field(default=10, ge=0, le=20)  # SQS long polling
    poll_max_messages: int = Field(default=10, ge=1, le=10)
    visibility_timeout_seconds: int = Field(default=30, ge=0)

    readiness_timeout_seconds: float = Field(default=2.0, gt=0)
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
