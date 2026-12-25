"""Names and tags of everything ``deploy.py`` creates, shared with ``teardown.py``."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import boto3

ROOT = Path(__file__).resolve().parent.parent
REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
OUTPUTS = ROOT / ".deploy" / "outputs.json"

PROJECT = "zeos-agentcore-warehouse-robots"
TAGS = {"project": PROJECT}

LAMBDA_ROLE = "zeos-warehouse-robot-sim-role"
LAMBDA_FUNCTION = "zeos-warehouse-robot-sim"
GATEWAY_ROLE = "zeos-warehouse-gateway-role"
POLICY_ENGINE = "zeos_warehouse_robots"
GATEWAY = "zeos-warehouse-robots"
ECR_REPO = "zeos-warehouse-robots"
RUNTIME_ROLE = "zeos-warehouse-mission-role"
RUNTIME = "zeos_warehouse_robots"


def session() -> boto3.Session:
    """The ambient AWS credentials (AWS_PROFILE, environment, or instance role)."""
    return boto3.Session(region_name=REGION)


def tag_list() -> list[dict[str, str]]:
    return [{"Key": k, "Value": v} for k, v in TAGS.items()]


def paged(call: Callable[..., dict[str, Any]], key: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
    """Every item of a ``nextToken``-paginated list call, across all pages.

    Stops at the first page without a string token, and raises if a token comes back
    twice, so a misbehaving (or mocked) client cannot make it loop forever.
    """
    token: str | None = None
    seen: set[str] = set()
    while True:
        page = call(**kwargs, **({"nextToken": token} if token else {}))
        yield from page.get(key, [])
        token = page.get("nextToken")
        if not isinstance(token, str) or not token:
            return
        if token in seen:
            raise RuntimeError(f"{getattr(call, '__name__', 'list call')} returned nextToken {token!r} twice")
        seen.add(token)


def find(call: Callable[..., dict[str, Any]], key: str, field: str, value: str, **kwargs: Any) -> dict[str, Any] | None:
    """The first item whose ``field`` equals ``value``, searching every page."""
    return next((item for item in paged(call, key, **kwargs) if item.get(field) == value), None)


def wait_for(check: Callable[[], bool], what: str, *, attempts: int = 60, delay: float = 5.0) -> None:
    """Poll ``check`` until it returns True. Raises ``TimeoutError`` rather than carrying on."""
    for _ in range(attempts):
        if check():
            return
        time.sleep(delay)
    raise TimeoutError(f"timed out after {attempts * delay:.0f}s waiting for {what}")
