"""AgentCore Runtime entrypoint.

"AgentCore runs the agent. ZEOS runs what's inside it." -- this module is the
line between the two made literal: AgentCore Runtime hosts this process (one
session, one microVM, scaling and observability courtesy of the platform);
everything this process does once invoked is drive a ZEOS kernel.

AgentCore Runtime starts the container by running whatever the image's
``CMD``/``ENTRYPOINT`` launches, but it does not otherwise execute a shell
startup sequence of its own -- so any setup this agent needs (logging config,
checking which case/machine to default to, importing the ZEOS kernel) has to
happen in this Python module, at import or call time, rather than being
assumed to have happened via a Docker ``ENTRYPOINT`` script or shell profile
before the process starts. Hence: all of it lives here, not in the
Dockerfile.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from zeos_agentcore.runner import Delivery, SeamNotWired, list_cases, run_case, stream_case

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("zeos_agentcore")

app = BedrockAgentCoreApp()

#: The case this deploy ships and proves by default. See ../cases/edge_patrol.
DEFAULT_CASE = os.environ.get("ZEOS_DEFAULT_CASE", "edge_patrol")


@app.entrypoint
def invoke(payload: dict[str, Any]):
    """AgentCore Runtime calls this once per ``POST /invocations``.

    Payload (all optional):
      ``case``      -- which bundled case to run (default: "edge_patrol")
      ``machine``   -- "scripted" (default, deterministic, no model) or
                        "bedrock" (live Claude seat via Amazon Bedrock,
                        once wired -- see machines/bedrock_seam.py)
      ``max_ticks`` -- how many kernel ticks to run (default: 64, enough for
                        a few spawn/exit laps of each job; this case's
                        scripts never reach a natural quiescent point since
                        every job respawns itself, so this is the run-length
                        knob, not just a safety cap)
      ``stream``    -- true to get the journal back as a Server-Sent Events
                        stream instead of one JSON document
      ``deliveries`` -- external events to put on the case's pipes, as a list
                        of ``{"pipe", "text", "at_tick"?}``. On a front-door
                        pipe (``front_door``'s ``frontdoor.mic`` or
                        ``user.commands``) the text is compiled as an
                        utterance from that pipe's principal, e.g.
                        ``[{"pipe": "frontdoor.mic",
                        "text": "bring me the window glass"}]``

    Returns the kernel's journal (one line per event, the same text
    ``zeos run`` or ``demo/counter/run.py`` would print on a laptop) plus a
    summary, or streams the same thing as SSE frames when ``stream`` is true.
    """
    payload = payload or {}
    case = str(payload.get("case") or DEFAULT_CASE)
    machine = str(payload.get("machine") or "scripted")
    max_ticks = int(payload.get("max_ticks") or 64)
    stream = bool(payload.get("stream", False))
    try:
        deliveries = [Delivery.from_payload(d) for d in payload.get("deliveries") or ()]
    except (TypeError, ValueError) as exc:
        return {"ok": False, "case": case, "machine": machine, "error": str(exc)}

    logger.info(
        "invocation: case=%s machine=%s stream=%s deliveries=%d",
        case,
        machine,
        stream,
        len(deliveries),
    )

    if case not in list_cases():
        return {
            "ok": False,
            "error": f"unknown case {case!r}",
            "available_cases": list_cases(),
        }

    if stream:
        # A plain ``return <generator>`` here, not ``yield from`` -- a single
        # ``yield`` anywhere in this function's body would make *every* call
        # to ``invoke()`` return a generator, even the non-streaming branch
        # above, which is why the streaming path is factored into its own
        # generator function instead.
        return _stream_response(case, machine, max_ticks, deliveries)

    try:
        result = run_case(case, machine=machine, max_ticks=max_ticks, deliveries=deliveries)
    except SeamNotWired as exc:
        return {
            "ok": False,
            "case": case,
            "machine": machine,
            "seam_status": "pending",
            "error": str(exc),
        }
    except ValueError as exc:
        # e.g. an unknown machine name -- a clean client error, not a 500.
        return {
            "ok": False,
            "case": case,
            "machine": machine,
            "error": str(exc),
        }

    response = result.as_dict()
    # A live run that stopped early (e.g. the model refused) still returns its
    # journal, but is not reported as a clean run.
    response["ok"] = result.error is None
    return response


def _stream_response(case: str, machine: str, max_ticks: int, deliveries: list[Delivery]):
    import json

    try:
        yield from stream_case(case, machine=machine, max_ticks=max_ticks, deliveries=deliveries)
    except SeamNotWired as exc:
        yield "data: " + json.dumps(
            {"ok": False, "seam_status": "pending", "error": str(exc)}
        ) + "\n\n"
    except ValueError as exc:
        # e.g. an unknown machine or a delivery to an undeclared pipe -- the same
        # clean client error the non-streaming path returns.
        yield "data: " + json.dumps({"ok": False, "error": str(exc)}) + "\n\n"


if __name__ == "__main__":
    app.run()
