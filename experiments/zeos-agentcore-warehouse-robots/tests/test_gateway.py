from __future__ import annotations

import json

import httpx
from botocore.credentials import Credentials
from zeos_warehouse.gateway import POLICY_SESSION_HEADER, McpGateway, OfflineGateway, outcome_from_response

DENIED = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": (
    "Tool Execution Denied: Tool call not allowed due to policy enforcement "
    "[Policy evaluation denied due to no_door_open_from_missions-r_abc123de]")}}
ALLOWED = {"jsonrpc": "2.0", "id": 1, "result": {"isError": False, "content": [{"type": "text", "text": "{\"status\":\"done\"}"}]}}


def test_denial_names_the_cedar_policy():
    outcome = outcome_from_response("door___open", {}, 200, json.dumps(DENIED))
    assert not outcome.allowed and outcome.denied_by == "no_door_open_from_missions"


def test_denial_names_every_policy_and_drops_the_id_suffix():
    message = "Policy evaluation denied due to drive_speed_cap-abc123, no_door_open_from_missions-r_abc123de]"
    outcome = outcome_from_response("drive___move", {}, 200, json.dumps({"error": {"message": message}}))
    assert outcome.denied_by == "drive_speed_cap,no_door_open_from_missions"


def test_allowed_call():
    outcome = outcome_from_response("drive___move", {}, 200, json.dumps(ALLOWED))
    assert outcome.allowed and outcome.denied_by is None


def test_tool_error_and_http_error_are_not_allowed():
    errored = {"result": {"isError": True, "content": [{"type": "text", "text": "boom"}]}}
    assert not outcome_from_response("arm___pick", {}, 200, json.dumps(errored)).allowed
    assert not outcome_from_response("arm___pick", {}, 403, "forbidden").allowed
    assert not outcome_from_response("arm___pick", {}, 200, "not json").allowed
    # A result with no content is not an explicit success.
    empty = outcome_from_response("arm___pick", {}, 200, json.dumps({"result": {}}))
    assert not empty.allowed and empty.unconfirmed


def test_mcp_client_signs_requests_and_sends_the_policy_session():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=DENIED)

    gateway = McpGateway("https://gw.example.com/mcp", region="us-east-1", session_id="mission-123",
                         credentials=Credentials("AKIDEXAMPLE", "secret"), http=httpx.Client(transport=httpx.MockTransport(handler)))
    outcome = gateway.call_tool("door___open", {"door": "dock-3"})
    assert outcome.denied_by == "no_door_open_from_missions"
    assert seen["headers"]["authorization"].startswith("AWS4-HMAC-SHA256")
    assert "bedrock-agentcore" in seen["headers"]["authorization"]
    assert seen["headers"][POLICY_SESSION_HEADER] == "mission-123"
    assert seen["body"]["method"] == "tools/call"
    assert seen["body"]["params"] == {"name": "door___open", "arguments": {"door": "dock-3"}}


def test_unreachable_gateway_fails_closed():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    gateway = McpGateway("https://gw.example.com/mcp", region="us-east-1", credentials=Credentials("a", "b"),
                         http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert not gateway.call_tool("drive___move", {"to": "A3", "speed_mm_s": 100}).allowed


def test_offline_gateway_mirrors_the_policies():
    gw = OfflineGateway()
    assert gw.call_tool("door___open", {"door": "d"}).denied_by == "no_door_open_from_missions"
    assert gw.call_tool("drive___move", {"to": "A", "speed_mm_s": 2000}).denied_by == "drive_speed_cap"
    assert gw.call_tool("drive___move", {"to": "A", "speed_mm_s": 1500}).allowed
    assert not gw.call_tool("drive___fly", {}).allowed
