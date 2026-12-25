"""Amazon Bedrock AgentCore Runtime entrypoint: one mission per invocation.

AgentCore Runtime gives each session its own microVM. Every invocation here boots a fresh
ZEOS kernel, runs the warehouse mission, and returns its journal and summary. The robot's
actuators are reached through AgentCore Gateway (``ZEOS_GATEWAY_URL``), signed with the
runtime's execution role, so Policy in AgentCore sees every actuation as coming from this
mission's identity. The Runtime session id is passed on as the policy session id.

Payload (all optional)::

    {"machine": "scripted" | "bedrock", "variant": null | "misgranted",
     "gateway": "live" | "offline", "model": "<inference profile id>"}
"""

from __future__ import annotations

import logging
import os
from typing import Any

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.runtime.context import RequestContext

from zeos_warehouse import config
from zeos_warehouse.bedrock_seat import DEFAULT_MODEL
from zeos_warehouse.gateway import Gateway, McpGateway, OfflineGateway
from zeos_warehouse.mission import MACHINES, VARIANTS, run_mission

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("zeos_warehouse")

app = BedrockAgentCoreApp()


def _gateway(kind: str, session_id: str | None) -> Gateway:
    if kind == "offline":
        return OfflineGateway()
    url = config.gateway_url()
    if not url:
        raise ValueError("ZEOS_GATEWAY_URL is not set on this runtime")
    return McpGateway(url, region=config.region(), session_id=session_id)


def handle(payload: dict[str, Any] | None, session_id: str | None) -> dict[str, Any]:
    payload = payload or {}
    machine = str(payload.get("machine") or "scripted")
    variant = payload.get("variant") or None
    gateway_kind = str(payload.get("gateway") or "live")
    model = str(payload.get("model") or DEFAULT_MODEL)
    if machine not in MACHINES:
        return {"ok": False, "error": f"unknown machine {machine!r}", "machines": list(MACHINES)}
    if variant is not None and variant not in VARIANTS:
        return {"ok": False, "error": f"unknown variant {variant!r}", "variants": sorted(VARIANTS)}
    if gateway_kind not in ("live", "offline"):
        return {"ok": False, "error": f"unknown gateway {gateway_kind!r}"}
    logger.info("mission: machine=%s variant=%s gateway=%s session=%s", machine, variant, gateway_kind, session_id)
    try:
        gateway = _gateway(gateway_kind, session_id)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    result = run_mission(
        machine=machine,
        variant=variant,
        gateway=gateway,
        model=model,
        aws_region=config.region(),
        session_id=session_id,
    )
    return {"ok": True, "session_id": session_id, **result.as_dict()}


@app.entrypoint
def invoke(payload: dict[str, Any], context: RequestContext) -> dict[str, Any]:
    return handle(payload, context.session_id if context is not None else None)


if __name__ == "__main__":
    app.run()
