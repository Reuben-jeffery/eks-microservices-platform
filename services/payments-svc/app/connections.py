"""Connection details: TLS toggles and credentials from AWS Secrets Manager.

Locally (Compose, kind) nothing here is set: DATABASE_URL / REDIS_URL carry
their own credentials and connections are plain TCP. On AWS:

  DB_SSL_MODE=require         Postgres over TLS (asyncpg ssl); "verify-full"
                              also checks the server cert (DB_SSL_ROOT_CERT = CA bundle)
  DATABASE_SECRET_ARN=...     RDS-managed secret {"username", "password"}; fills
                              the credentials into DATABASE_URL
  REDIS_TLS=true              rediss:// (ElastiCache transit encryption)
  REDIS_AUTH_SECRET_ARN=...   secret {"auth_token"}; becomes the Redis password

Used by the app (lifespan) and by the database bootstrap job (app/bootstrap_db.py).
"""

import json
import ssl
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from sqlalchemy.engine import make_url

SSL_MODES = ("disable", "require", "verify-full")
SecretFetcher = Callable[[str], dict[str, Any]]


def db_connect_args(mode: str, root_cert: str | None = None) -> dict[str, Any]:
    """asyncpg connect_args for a DB_SSL_MODE value."""
    if mode == "disable":
        return {}
    if mode == "require":
        # Like libpq sslmode=require: encrypted, server certificate not verified.
        return {"ssl": "require"}
    if mode == "verify-full":
        # Verify the chain and the hostname (RDS: pass the RDS CA bundle).
        return {"ssl": ssl.create_default_context(cafile=root_cert)}
    raise ValueError(f"DB_SSL_MODE must be one of {SSL_MODES}, got {mode!r}")


def with_db_credentials(url: str, username: str, password: str) -> str:
    """Return DATABASE_URL with these credentials (quoted safely)."""
    return make_url(url).set(username=username, password=password).render_as_string(hide_password=False)


def redis_url_with(url: str, *, tls: bool, password: str | None = None) -> str:
    """Return REDIS_URL switched to rediss:// when tls, with password if given."""
    parts = urlsplit(url)
    scheme = "rediss" if tls or parts.scheme == "rediss" else parts.scheme
    netloc = parts.netloc
    if password is not None:
        host = netloc.rsplit("@", 1)[-1]
        netloc = f":{quote(password, safe='')}@{host}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def secrets_manager_fetcher(region: str, endpoint_url: str | None) -> SecretFetcher:
    """Reads a JSON secret with boto3 (credentials from EKS Pod Identity)."""

    def fetch(secret_id: str) -> dict[str, Any]:
        import boto3

        client = boto3.client("secretsmanager", region_name=region, endpoint_url=endpoint_url)
        return json.loads(client.get_secret_value(SecretId=secret_id)["SecretString"])

    return fetch


def resolve_database_url(url: str, secret_arn: str | None, fetch: SecretFetcher) -> str:
    if not secret_arn:
        return url
    secret = fetch(secret_arn)
    return with_db_credentials(url, secret["username"], secret["password"])


def resolve_redis_url(url: str, *, tls: bool, secret_arn: str | None, fetch: SecretFetcher) -> str:
    password = fetch(secret_arn)["auth_token"] if secret_arn else None
    return redis_url_with(url, tls=tls, password=password)
