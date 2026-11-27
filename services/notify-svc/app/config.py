from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Required
    redis_url: str = Field(description="Redis URL for the dedupe store, e.g. redis://:pass@host:6379/1")

    # TLS + Secrets Manager (see app/connections.py). Off by default for local runs.
    redis_tls: bool = False
    redis_auth_secret_arn: str | None = None

    # AWS / LocalStack. Leave AWS_ENDPOINT_URL unset to talk to real AWS.
    aws_endpoint_url: str | None = None
    aws_region: str = "us-east-1"
    notify_queue_name: str = "notify-q"

    # Queue consumer
    consumer_enabled: bool = True
    poll_wait_seconds: int = Field(default=10, ge=0, le=20)  # SQS long polling
    poll_max_messages: int = Field(default=10, ge=1, le=10)
    visibility_timeout_seconds: int = Field(default=30, ge=0)

    # Idempotency (Redis SET NX)
    dedupe_ttl_seconds: int = Field(default=86_400, gt=0)  # remember sent event ids for 24 h
    # How long an in-progress claim blocks other workers. Must cover the
    # visibility timeout, so a redelivery during processing sees the claim.
    claim_ttl_seconds: int | None = Field(default=None, gt=0)

    readiness_timeout_seconds: float = Field(default=2.0, gt=0)
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _default_claim_ttl(self) -> "Settings":
        if self.claim_ttl_seconds is None:
            self.claim_ttl_seconds = max(self.visibility_timeout_seconds, 1)
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
