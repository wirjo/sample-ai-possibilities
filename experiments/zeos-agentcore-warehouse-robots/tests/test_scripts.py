"""The deploy and teardown scripts, without touching AWS."""

from __future__ import annotations

import re
from unittest import mock

import pytest

import deploy
import resources
import teardown
from zeos_warehouse.tools import TOOLS, tool_name

ARN = "arn:aws:bedrock-agentcore:us-east-1:account-id:gateway/zeos-warehouse-robots-abc"


def test_every_policy_names_the_gateway_and_real_tools():
    statements = deploy.policy_statements(ARN)
    assert set(statements) == {"permit_robot_tools", "no_door_open_from_missions", "drive_speed_cap", "work_order_prompt_attack"}
    tools = {tool_name(target, t["name"]) for target, ts in TOOLS.items() for t in ts}
    for name, statement in statements.items():
        assert "__GATEWAY_ARN__" not in statement
        for action in re.findall(r'AgentCore::Action::"([^"]+)"', statement):
            assert action in tools, f"{name} names unknown action {action}"


def test_speed_cap_policy_matches_the_tool_catalogue():
    from zeos_warehouse.tools import SPEED_CAP_MM_S

    assert f"speed_mm_s > {SPEED_CAP_MM_S}" in deploy.policy_statements(ARN)["drive_speed_cap"]


def test_teardown_is_a_dry_run_by_default(capsys):
    client = mock.MagicMock()
    # Every list call teardown makes gets a real page: an unconfigured MagicMock page
    # hands back a truthy MagicMock "nextToken".
    client.describe_log_groups.return_value = {"logGroups": [{"logGroupName": f"/aws/bedrock-agentcore/runtimes/{resources.RUNTIME}-x"}]}
    client.list_agent_runtimes.return_value = {"agentRuntimes": [{"agentRuntimeName": resources.RUNTIME, "agentRuntimeId": "rt-1"}]}
    client.list_gateways.return_value = {"items": [{"name": resources.GATEWAY, "gatewayId": "gw-1"}]}
    client.list_gateway_targets.return_value = {"items": [{"name": "drive", "targetId": "t-1"}]}
    client.list_policy_engines.return_value = {"policyEngines": [{"name": resources.POLICY_ENGINE, "policyEngineId": "pe-1"}]}
    client.list_policies.return_value = {"policies": [{"name": "drive_speed_cap", "policyId": "p-1"}]}
    with mock.patch.object(resources, "session") as session, mock.patch("sys.argv", ["teardown.py"]):
        session.return_value.client.return_value = client
        assert teardown.main() == 0
    out = capsys.readouterr().out
    assert "would delete  AgentCore Runtime" in out and "dry run" in out
    for method in ("delete_agent_runtime", "delete_gateway", "delete_policy", "delete_policy_engine",
                   "delete_function", "delete_role", "delete_repository", "delete_log_group"):
        getattr(client, method).assert_not_called()


def test_guardrail_call_and_aggregation_stay_on_one_line():
    # Split across lines, Policy in AgentCore evaluated the aggregation as a record and
    # every work order was denied with an evaluation error (seen live, not documented).
    statement = deploy.policy_statements(ARN)["work_order_prompt_attack"]
    line = next(line for line in statement.splitlines() if "BedrockGuardrails::PromptAttack" in line)
    assert ".maxConfidenceScore().greaterThan(" in line


def test_paged_follows_tokens_and_stops():
    pages = {None: {"items": [1], "nextToken": "a"}, "a": {"items": [2], "nextToken": "b"}, "b": {"items": [3]}}
    call = mock.Mock(side_effect=lambda nextToken=None: pages[nextToken])
    assert list(resources.paged(call, "items")) == [1, 2, 3]


def test_paged_stops_on_a_non_string_token():
    call = mock.Mock(return_value={"items": [1], "nextToken": mock.MagicMock()})
    assert list(resources.paged(call, "items")) == [1]
    assert call.call_count == 1


def test_paged_raises_on_a_repeated_token():
    call = mock.Mock(return_value={"items": [1], "nextToken": "same"})
    with pytest.raises(RuntimeError, match="twice"):
        list(resources.paged(call, "items"))
