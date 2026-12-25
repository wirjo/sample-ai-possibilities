"""Where the deployed resources are: environment variables first, then ``.deploy/outputs.json``.

``scripts/deploy.py`` writes ``.deploy/outputs.json`` (git-ignored). Inside AgentCore Runtime
the deploy script sets ``ZEOS_GATEWAY_URL`` on the runtime instead.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

__all__ = ["EXPERIMENT_DIR", "OUTPUTS_FILE", "region", "outputs", "gateway_url"]

EXPERIMENT_DIR = Path(__file__).resolve().parents[2]
OUTPUTS_FILE = EXPERIMENT_DIR / ".deploy" / "outputs.json"


def region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


def outputs() -> dict[str, Any]:
    if OUTPUTS_FILE.is_file():
        return json.loads(OUTPUTS_FILE.read_text(encoding="utf-8"))
    return {}


def gateway_url() -> str | None:
    return os.environ.get("ZEOS_GATEWAY_URL") or outputs().get("gateway_url")
