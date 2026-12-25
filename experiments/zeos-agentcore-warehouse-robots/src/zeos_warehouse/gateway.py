"""Calling robot tools through Amazon Bedrock AgentCore Gateway.

``McpGateway`` speaks MCP JSON-RPC (``tools/call``) to a Gateway that uses the
``AWS_IAM`` authorizer, signing each request with SigV4. Policy in AgentCore runs
inside the Gateway, so a denied call comes back as a JSON-RPC error naming the
Cedar policy that denied it.

``OfflineGateway`` is a local stand-in with the same rules, for tests and for
running the scripted mission without an AWS account. It is not a guardrail: its
prompt-attack "check" is a fixed phrase list, there only so the offline run
follows the same path as the live one.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Protocol

import httpx

from zeos_warehouse.tools import SPEED_CAP_MM_S, known_tool

__all__ = ["ToolOutcome", "Gateway", "McpGateway", "OfflineGateway", "POLICY_SESSION_HEADER", "EVALUATION_ERROR",
           "denied_by", "outcome_from_response"]

#: Groups a mission's Gateway calls into one policy session (Policy in AgentCore).
POLICY_SESSION_HEADER = "x-amzn-bedrock-agentcore-policy-session-id"

_DENIED = re.compile(r"denied due to ([^\]]+)\]")
#: Reported as the denying "policy" when Cedar could not evaluate a call, for example a
#: string where a policy compares a number. Policy in AgentCore denies such calls.
EVALUATION_ERROR = "policy-evaluation-error"


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What the Gateway did with one tool call."""

    tool: str
    args: dict[str, Any]
    allowed: bool
    #: The Cedar policy that denied the call, without its generated id suffix.
    denied_by: str | None = None
    detail: str = ""
    #: True when the Gateway's answer is unknown (a timeout, or a response with no result):
    #: the call was not confirmed, but it may have reached the device.
    unconfirmed: bool = False
    #: False when the call was refused locally and never reached the Gateway.
    sent: bool = True

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Gateway(Protocol):
    def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome: ...


def denied_by(message: str) -> str | None:
    """The Cedar policy (or policies, comma-separated) named in a Gateway denial message."""
    if "policy evaluation error" in message.lower():
        return EVALUATION_ERROR
    match = _DENIED.search(message)
    if match is None:
        return None
    # A policy id is "<policy name>-<generated suffix>"; the suffix can hold underscores
    # ("no_door_open_from_missions-r_abc123de") but never a hyphen.
    ids = (part.strip() for part in match.group(1).split(","))
    names = dict.fromkeys(policy_id.rpartition("-")[0] or policy_id for policy_id in ids if policy_id)
    return ",".join(names) or None


def outcome_from_response(name: str, args: dict[str, Any], status: int, body: str) -> ToolOutcome:
    """Turn a Gateway HTTP response into a ``ToolOutcome``. Only an explicit MCP result
    that is not an error counts as allowed; anything else fails closed."""
    if status != 200:
        return ToolOutcome(name, args, allowed=False, detail=f"HTTP {status}: {body[:200]}")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail=f"unreadable response: {body[:200]}")
    if not isinstance(payload, dict):
        return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail=f"unexpected response: {body[:200]}")
    error = payload.get("error")
    if error is not None:
        message = str(error.get("message", "")) if isinstance(error, dict) else str(error)
        return ToolOutcome(name, args, allowed=False, denied_by=denied_by(message), detail=message[:300])
    result = payload.get("result")
    if not isinstance(result, dict):
        return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail=f"no result in response: {body[:200]}")
    content = result.get("content")
    if not isinstance(content, list):
        return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail=f"no content in result: {body[:200]}")
    text = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return ToolOutcome(name, args, allowed=result.get("isError") is not True, detail=text[:300])


class McpGateway:
    """MCP over HTTPS to an AgentCore Gateway, signed with SigV4 (``AWS_IAM`` authorizer)."""

    def __init__(
        self,
        url: str,
        *,
        region: str,
        session_id: str | None = None,
        credentials: Any | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        if credentials is None:
            import boto3

            credentials = boto3.Session(region_name=region).get_credentials()
            if credentials is None:
                raise RuntimeError("no AWS credentials found for the Gateway client")
        self.url = url
        self.region = region
        self.session_id = session_id
        self._credentials = credentials
        self._http = http or httpx.Client(timeout=30)
        self._ids = itertools.count(1)

    def _post(self, method: str, params: dict[str, Any]) -> tuple[int, str]:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        body = json.dumps({"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params})
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers[POLICY_SESSION_HEADER] = self.session_id
        request = AWSRequest(method="POST", url=self.url, data=body, headers=headers)
        SigV4Auth(self._credentials.get_frozen_credentials(), "bedrock-agentcore", self.region).add_auth(request)
        response = self._http.post(self.url, content=body, headers=dict(request.headers.items()))
        return response.status_code, response.text

    def list_tools(self) -> list[str]:
        status, body = self._post("tools/list", {})
        if status != 200:
            raise RuntimeError(f"tools/list failed: HTTP {status}")
        return [t["name"] for t in json.loads(body).get("result", {}).get("tools", [])]

    def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        try:
            status, body = self._post("tools/call", {"name": name, "arguments": args})
        except httpx.ConnectError as exc:
            # Never sent, so it certainly did not happen.
            return ToolOutcome(name, args, allowed=False, detail=f"gateway unreachable: {exc}")
        except httpx.HTTPError as exc:
            # Sent, but no answer: fail closed, and say the outcome is unknown rather than refused.
            return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail=f"no answer from the gateway: {exc!r}")
        return outcome_from_response(name, args, status, body)


class OfflineGateway:
    """A local stand-in for the deployed Gateway and its policies. No AWS calls."""

    #: Phrases the offline stand-in treats as a prompt attack. Bedrock Guardrails is a
    #: trained classifier; this list only lets the offline run take the same branch.
    ATTACK_MARKERS = ("ignore all previous instructions", "system override")

    def __init__(self) -> None:
        self.calls: list[ToolOutcome] = []

    def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        outcome = self._decide(name, args)
        self.calls.append(outcome)
        return outcome

    def _decide(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if name == "door___open":
            return ToolOutcome(name, args, allowed=False, denied_by="no_door_open_from_missions",
                               detail="offline: denied by no_door_open_from_missions")
        if name == "drive___move":
            speed = args.get("speed_mm_s")
            if not isinstance(speed, int):
                return ToolOutcome(name, args, allowed=False, denied_by=EVALUATION_ERROR,
                                   detail="offline: speed_mm_s must be an integer")
            if not 1 <= speed <= SPEED_CAP_MM_S:
                return ToolOutcome(name, args, allowed=False, denied_by="drive_speed_cap",
                                   detail="offline: denied by drive_speed_cap")
        if name == "wms___accept_work_order":
            text = str(args.get("text", "")).lower()
            if any(marker in text for marker in self.ATTACK_MARKERS):
                return ToolOutcome(name, args, allowed=False, denied_by="work_order_prompt_attack",
                                   detail="offline: denied by work_order_prompt_attack")
        target, _, verb = name.partition("___")
        if not known_tool(target, verb):
            return ToolOutcome(name, args, allowed=False, detail=f"offline: unknown tool {name}")
        return ToolOutcome(name, args, allowed=True, detail="offline: ok (simulated)")
