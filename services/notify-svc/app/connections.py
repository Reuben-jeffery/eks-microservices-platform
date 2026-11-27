"""Redis connection details: TLS toggle and AUTH token from AWS Secrets Manager.

Locally (Compose, kind) nothing here is set: REDIS_URL carries its own password
and the connection is plain TCP. On AWS:

  REDIS_TLS=true              rediss:// (ElastiCache transit encryption)
  REDIS_AUTH_SECRET_ARN=...   secret {"auth_token"}; becomes the Redis password

(Same helpers as orders-svc's app/connections.py, Redis part only.)
"""

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

SecretFetcher = Callable[[str], dict[str, Any]]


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


def resolve_redis_url(url: str, *, tls: bool, secret_arn: str | None, fetch: SecretFetcher | None) -> str:
    password = fetch(secret_arn)["auth_token"] if secret_arn and fetch else None
    return redis_url_with(url, tls=tls, password=password)
