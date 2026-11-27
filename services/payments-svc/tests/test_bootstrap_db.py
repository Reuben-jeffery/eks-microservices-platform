import asyncio
import re

import pytest

import app.bootstrap_db as boot
from app.bootstrap_db import asyncpg_dsn, ensure_database, target_from_url


class FakePostgres:
    """Just enough of Postgres for the bootstrap: roles, databases, membership,
    and server-side format() quoting. Records every executed statement."""

    def __init__(self, admin: str = "platform_admin", roles=(), databases=None) -> None:
        self.admin = admin
        self.roles = {admin, *roles}
        self.passwords: dict[str, str] = {}
        self.databases: dict[str, str] = dict(databases or {})
        self.members: set[str] = set()
        self.executed: list[str] = []
        self.closed = False

    @staticmethod
    def _format(template: str, args) -> str:
        it = iter(args)
        return re.sub(r"%[IL]", lambda m: f'"{next(it)}"' if m.group() == "%I" else "'" + next(it).replace("'", "''") + "'", template)

    async def fetchval(self, query: str, *args):
        if query == "SELECT current_user":
            return self.admin
        if query.startswith("SELECT format('"):
            return self._format(query.split("'")[1], args)
        if "FROM pg_roles" in query:
            return 1 if args[0] in self.roles else None
        if "pg_has_role" in query:
            return args[0] in self.members or args[0] == self.admin
        if "FROM pg_database" in query:
            return self.databases.get(args[0])
        raise AssertionError(f"unexpected query {query!r}")

    async def execute(self, statement: str):
        self.executed.append(statement)
        if m := re.fullmatch(r'CREATE ROLE "(.+)" LOGIN PASSWORD \'(.*)\'', statement):
            self.roles.add(m[1]); self.passwords[m[1]] = m[2]
        elif m := re.fullmatch(r'ALTER ROLE "(.+)" WITH LOGIN PASSWORD \'(.*)\'', statement):
            self.passwords[m[1]] = m[2]
        elif m := re.fullmatch(r'GRANT "(.+)" TO CURRENT_USER', statement):
            self.members.add(m[1])
        elif m := re.fullmatch(r'CREATE DATABASE "(.+)" OWNER "(.+)"', statement):
            self.databases[m[1]] = m[2]
        elif not statement.startswith("REVOKE ALL ON DATABASE"):
            raise AssertionError(f"unexpected statement {statement!r}")

    async def close(self):
        self.closed = True


def run(coro):
    return asyncio.run(coro)


def test_fresh_server_creates_role_grant_and_database() -> None:
    pg = FakePostgres()

    actions = run(ensure_database(pg, "payments_app", "pw", "payments"))

    assert actions == [
        "role payments_app created",
        "granted payments_app to platform_admin",
        "database payments created (owner payments_app)",
    ]
    assert pg.databases == {"payments": "payments_app"}
    assert 'REVOKE ALL ON DATABASE "payments" FROM PUBLIC' in pg.executed


def test_second_run_changes_nothing_but_the_password_sync() -> None:
    pg = FakePostgres()
    run(ensure_database(pg, "payments_app", "pw", "payments"))
    pg.executed.clear()

    actions = run(ensure_database(pg, "payments_app", "pw2", "payments"))

    assert actions == ["role payments_app exists: password synced", "database payments exists"]
    assert pg.executed == ["ALTER ROLE \"payments_app\" WITH LOGIN PASSWORD 'pw2'"]  # no CREATE, no GRANT
    assert pg.passwords["payments_app"] == "pw2"


def test_role_equal_to_admin_is_never_altered() -> None:
    pg = FakePostgres(admin="orders")  # Compose/kind style: one superuser for everything

    actions = run(ensure_database(pg, "orders", "pw", "payments"))

    assert actions[0] == "role orders is the admin user: left unchanged"
    assert not any(s.startswith(("ALTER ROLE", "CREATE ROLE", "GRANT")) for s in pg.executed)
    assert pg.databases == {"payments": "orders"}


def test_existing_database_with_other_owner_is_left_alone() -> None:
    pg = FakePostgres(roles={"payments_app"}, databases={"payments": "orders"})

    actions = run(ensure_database(pg, "payments_app", "pw", "payments"))

    assert actions[-1] == "database payments exists, owned by orders: left unchanged"
    assert not any(s.startswith("CREATE DATABASE") for s in pg.executed)


def test_password_is_quoted_by_postgres_and_never_in_actions() -> None:
    pg = FakePostgres()
    tricky = "it's'; DROP ROLE x; --"

    actions = run(ensure_database(pg, "payments_app", tricky, "payments"))

    assert pg.passwords["payments_app"] == tricky.replace("'", "''")  # quoted as one literal
    assert not any(tricky in a for a in actions)


@pytest.mark.parametrize("url", ["postgresql+asyncpg://host/payments", "postgresql+asyncpg://u:p@host/"])
def test_target_url_must_have_user_password_and_database(url) -> None:
    with pytest.raises(SystemExit):
        target_from_url(url)


def test_asyncpg_dsn_drops_the_sqlalchemy_driver() -> None:
    assert asyncpg_dsn("postgresql+asyncpg://a:b@h:5432/postgres") == "postgresql://a:b@h:5432/postgres"


def test_main_uses_secret_for_admin_retries_and_closes(monkeypatch) -> None:
    pg, calls = FakePostgres(), []

    async def connect(dsn, **kwargs):
        calls.append((dsn, kwargs))
        if len(calls) == 1:
            raise OSError("connection refused")  # database still starting
        return pg

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://payments_app:apppw@db:5432/payments")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_URL", "postgresql+asyncpg://placeholder@db:5432/postgres")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_SECRET_ARN", "arn:rds-master")
    monkeypatch.setenv("DB_SSL_MODE", "require")
    monkeypatch.setattr(boot, "secrets_manager_fetcher",
                        lambda region, endpoint: lambda arn: {"username": "platform_admin", "password": "adminpw"})
    real_sleep = asyncio.sleep  # boot.asyncio *is* asyncio: keep the original, or the fake recurses
    monkeypatch.setattr(boot.asyncio, "sleep", lambda _s: real_sleep(0))

    actions = run(boot.main(connect=connect, attempts=3))

    assert len(calls) == 2  # one retry
    dsn, kwargs = calls[-1]
    assert dsn == "postgresql://platform_admin:adminpw@db:5432/postgres"
    assert kwargs["ssl"] == "require"
    assert "database payments created (owner payments_app)" in actions
    assert pg.closed
