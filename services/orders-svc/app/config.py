from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (no .env file is read
    inside the container; docker compose / Kubernetes inject the values)."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Required: no defaults, so a missing value fails fast at startup.
    database_url: str = Field(description="SQLAlchemy async URL, e.g. postgresql+asyncpg://user:pass@host:5432/db")
    redis_url: str = Field(description="Redis URL, e.g. redis://:pass@host:6379/0")

    cache_ttl_seconds: int = Field(default=60, ge=1)
    readiness_timeout_seconds: float = Field(default=2.0, gt=0)
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
