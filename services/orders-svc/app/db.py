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
        # Used by the test suite (in-memory SQLite shared across connections).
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


async def create_schema(engine: AsyncEngine) -> None:
    """Create tables if missing. Fine for this service's first iteration;
    switch to Alembic migrations before the schema starts evolving."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
