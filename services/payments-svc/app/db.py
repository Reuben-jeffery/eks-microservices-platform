from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.connections import db_connect_args


class Base(DeclarativeBase):
    pass


def make_engine(settings: Settings) -> AsyncEngine:
    url = settings.database_url
    if url.startswith("sqlite"):
        return create_async_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    return create_async_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args=db_connect_args(settings.db_ssl_mode, settings.db_ssl_root_cert),
    )


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


# Arbitrary app-wide key for pg_advisory_xact_lock (orders-svc's Alembic uses 727001).
SCHEMA_LOCK_KEY = 727002


async def create_schema(engine: AsyncEngine) -> None:
    """Create missing tables/types. Several replicas start at once (Kubernetes),
    and concurrent create_all on an empty database races on CREATE TYPE
    ("duplicate key ... pg_type_typname_nsp_index"). A transaction-scoped
    advisory lock makes them run one at a time; the lock is released at COMMIT."""
    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": SCHEMA_LOCK_KEY})
        await conn.run_sync(Base.metadata.create_all)
