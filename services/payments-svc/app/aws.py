import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config

from app.config import Settings

logger = logging.getLogger("payments-svc.aws")


@dataclass
class AwsClients:
    sqs: Any
    events: Any


def make_aws_clients(settings: Settings) -> AwsClients:
    """boto3 clients. endpoint_url comes from AWS_ENDPOINT_URL (LocalStack locally,
    unset in real AWS). boto3 is synchronous, so callers wrap calls in
    asyncio.to_thread to keep the event loop free."""
    cfg = Config(
        region_name=settings.aws_region,
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=2,
        read_timeout=settings.poll_wait_seconds + 5,  # must exceed the long-poll wait
    )
    kwargs = {"endpoint_url": settings.aws_endpoint_url, "config": cfg}
    return AwsClients(sqs=boto3.client("sqs", **kwargs), events=boto3.client("events", **kwargs))


async def resolve_queue_url(sqs: Any, queue_name: str) -> str:
    resp = await asyncio.to_thread(sqs.get_queue_url, QueueName=queue_name)
    return resp["QueueUrl"]


async def put_event(events: Any, *, bus: str, source: str, detail_type: str, detail: dict) -> str:
    """Publish one event; raise if EventBridge rejected it."""
    resp = await asyncio.to_thread(
        events.put_events,
        Entries=[{"EventBusName": bus, "Source": source, "DetailType": detail_type, "Detail": json.dumps(detail)}],
    )
    entry = resp["Entries"][0]
    if resp.get("FailedEntryCount", 0) or "EventId" not in entry:
        raise RuntimeError(f"EventBridge rejected {detail_type}: {entry.get('ErrorCode')} {entry.get('ErrorMessage')}")
    return entry["EventId"]
