import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app import models  # noqa: F401 - registers tables on Base.metadata
from app.connections import db_connect_args, resolve_database_url, secrets_manager_fetcher
from app.db import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Serialises concurrent `alembic upgrade` runs (e.g. two pods/jobs) on Postgres.
MIGRATION_LOCK_ID = 727_001


def database_url() -> str:
    """DATABASE_URL, with credentials from DATABASE_SECRET_ARN if set (as in the app)."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL must be set to run migrations")
    secret_arn = os.environ.get("DATABASE_SECRET_ARN") or None
    fetch = secrets_manager_fetcher(os.environ.get("AWS_REGION", "us-east-1"), os.environ.get("AWS_ENDPOINT_URL") or None)
    return resolve_database_url(url, secret_arn, fetch)


def connect_args() -> dict:
    """DB_SSL_MODE / DB_SSL_ROOT_CERT, as in the app (disable when unset)."""
    return db_connect_args(os.environ.get("DB_SSL_MODE", "disable"), os.environ.get("DB_SSL_ROOT_CERT") or None)


def run_migrations_offline() -> None:
    context.configure(url=database_url(), target_metadata=target_metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    is_postgres = connection.dialect.name == "postgresql"
    if is_postgres:
        connection.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
    try:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    finally:
        if is_postgres:
            connection.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_LOCK_ID})
            connection.commit()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool, connect_args=connect_args())
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
