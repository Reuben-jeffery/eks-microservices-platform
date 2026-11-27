"""Create payments-svc's database and login role if they don't exist.

Run by the Helm pre-install/pre-upgrade hook Job (`python -m app.bootstrap_db`)
before the app starts. Idempotent: safe to run on every install and upgrade.

The app's own DATABASE_URL says what to create (its user, password and
database name). The admin connection says how:

  BOOTSTRAP_ADMIN_URL         admin URL to a maintenance database, e.g.
                              postgresql+asyncpg://admin:pw@host:5432/postgres
  BOOTSTRAP_ADMIN_SECRET_ARN  optional: RDS master-user secret; fills the admin
                              credentials into BOOTSTRAP_ADMIN_URL (AWS)
  DB_SSL_MODE / DB_SSL_ROOT_CERT   TLS, as in the app

Steps:
  1. role:     CREATE ROLE <user> LOGIN PASSWORD ... if missing,
               else ALTER ROLE ... PASSWORD (keeps it in sync with the Secret)
  2. membership: GRANT <user> TO CURRENT_USER if needed (RDS's master user is
               not a superuser; it must be able to SET ROLE to the owner)
  3. database: CREATE DATABASE <db> OWNER <user> if missing, then
               REVOKE ALL ON DATABASE <db> FROM PUBLIC
Identifiers and the password are quoted by Postgres itself (format %I / %L).
The password is never logged.
"""

import asyncio
import logging
import os
import sys
from typing import Any, Protocol

from sqlalchemy.engine import make_url

from app.connections import db_connect_args, resolve_database_url, secrets_manager_fetcher

logger = logging.getLogger("payments-svc.bootstrap_db")


class Conn(Protocol):
    async def fetchval(self, query: str, *args: Any) -> Any: ...
    async def execute(self, query: str, *args: Any) -> Any: ...


async def _run_formatted(conn: Conn, template: str, *args: str) -> None:
    """Let Postgres quote identifiers (%I) and literals (%L), then run it."""
    placeholders = ", ".join(f"${i}::text" for i in range(1, len(args) + 1))
    statement = await conn.fetchval(f"SELECT format('{template}', {placeholders})", *args)
    await conn.execute(statement)


async def ensure_database(conn: Conn, role: str, password: str, database: str) -> list[str]:
    """Converge role + database; returns what was done (for logs and tests)."""
    actions: list[str] = []
    admin = await conn.fetchval("SELECT current_user")

    if role == admin:
        actions.append(f"role {role} is the admin user: left unchanged")
    elif await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
        await _run_formatted(conn, "ALTER ROLE %I WITH LOGIN PASSWORD %L", role, password)
        actions.append(f"role {role} exists: password synced")
    else:
        await _run_formatted(conn, "CREATE ROLE %I LOGIN PASSWORD %L", role, password)
        actions.append(f"role {role} created")

    if role != admin and not await conn.fetchval("SELECT pg_has_role(current_user, $1, 'MEMBER')", role):
        await _run_formatted(conn, "GRANT %I TO CURRENT_USER", role)
        actions.append(f"granted {role} to {admin}")

    owner = await conn.fetchval(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = $1", database
    )
    if owner is None:
        await _run_formatted(conn, "CREATE DATABASE %I OWNER %I", database, role)
        await _run_formatted(conn, "REVOKE ALL ON DATABASE %I FROM PUBLIC", database)
        actions.append(f"database {database} created (owner {role})")
    elif owner != role:
        actions.append(f"database {database} exists, owned by {owner}: left unchanged")
    else:
        actions.append(f"database {database} exists")
    return actions


def target_from_url(app_url: str) -> tuple[str, str, str]:
    """(role, password, database) from the app's DATABASE_URL."""
    url = make_url(app_url)
    if not (url.username and url.password and url.database):
        raise SystemExit("DATABASE_URL must include user, password and database name")
    return url.username, url.password, url.database


def asyncpg_dsn(sqlalchemy_url: str) -> str:
    return make_url(sqlalchemy_url).set(drivername="postgresql").render_as_string(hide_password=False)


async def main(connect=None, attempts: int | None = None) -> list[str]:
    import asyncpg

    connect = connect or asyncpg.connect
    attempts = attempts or int(os.environ.get("BOOTSTRAP_CONNECT_ATTEMPTS", "10"))
    role, password, database = target_from_url(os.environ["DATABASE_URL"])

    region, endpoint = os.environ.get("AWS_REGION", "us-east-1"), os.environ.get("AWS_ENDPOINT_URL") or None
    admin_url = await asyncio.to_thread(
        resolve_database_url,
        os.environ["BOOTSTRAP_ADMIN_URL"],
        os.environ.get("BOOTSTRAP_ADMIN_SECRET_ARN") or None,
        secrets_manager_fetcher(region, endpoint),
    )
    ssl_args = db_connect_args(os.environ.get("DB_SSL_MODE", "disable"), os.environ.get("DB_SSL_ROOT_CERT") or None)

    for attempt in range(1, attempts + 1):  # the database may still be starting
        try:
            conn = await connect(asyncpg_dsn(admin_url), timeout=10, **ssl_args)
            break
        except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
            if attempt == attempts:
                raise
            logger.warning("connect attempt %d/%d failed: %r; retrying", attempt, attempts, exc)
            await asyncio.sleep(min(2 * attempt, 10))
    try:
        actions = await ensure_database(conn, role, password, database)
    finally:
        await conn.close()
    for action in actions:
        logger.info(action)
    return actions


if __name__ == "__main__":
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    asyncio.run(main())
