"""The deploy and teardown scripts, without touching AWS."""

from __future__ import annotations

import re
from unittest import mock

import pytest
from botocore.exceptions import ClientError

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


class PolicyControl:
    """A stub control-plane client holding policies by id; records calls in order."""

    def __init__(self, policies: dict[str, dict]):
        self.policies = policies
        self.calls: list[tuple[str, str]] = []

    def list_policies(self, **_):
        return {"policies": [{"name": p["name"], "policyId": pid} for pid, p in self.policies.items()]}

    def get_policy(self, policyEngineId, policyId):
        if policyId not in self.policies:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, "GetPolicy")
        return self.policies[policyId]

    def create_policy(self, policyEngineId, name, definition, validationMode, enforcementMode):
        pid = f"{name}-new"
        self.policies[pid] = {"name": name, "status": "ACTIVE", "enforcementMode": enforcementMode, "definition": definition}
        self.calls.append(("create", name))
        return {"policyId": pid}

    def update_policy(self, policyEngineId, policyId, definition, validationMode, enforcementMode):
        self.policies[policyId].update(status="ACTIVE", enforcementMode=enforcementMode, definition=definition)
        self.calls.append(("update", self.policies[policyId]["name"]))

    def delete_policy(self, policyEngineId, policyId):
        self.calls.append(("delete", self.policies.pop(policyId)["name"]))

    def get_waiter(self, _name):
        return mock.Mock()


def test_policies_are_created_forbids_first_and_permit_last():
    ctl = PolicyControl({})
    deploy.deploy_policies(ctl, "pe-1", ARN)
    created = [name for verb, name in ctl.calls if verb == "create"]
    assert created[-1] == "permit_robot_tools"
    assert set(created) == set(deploy.policy_statements(ARN))


def test_redeploy_repairs_failed_and_log_only_policies():
    statements = deploy.policy_statements(ARN)

    def policy(name, **state):
        return {"name": name, "definition": {"policy": {"statement": statements[name]}}, **state}

    ctl = PolicyControl({
        "p-door": policy("no_door_open_from_missions", status="CREATE_FAILED", enforcementMode="ACTIVE"),
        "p-speed": policy("drive_speed_cap", status="ACTIVE", enforcementMode="LOG_ONLY"),
        "p-wo": policy("work_order_prompt_attack", status="ACTIVE", enforcementMode="ACTIVE"),
        "p-permit": policy("permit_robot_tools", status="ACTIVE", enforcementMode="ACTIVE"),
    })
    deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("delete", "no_door_open_from_missions") in ctl.calls and ("create", "no_door_open_from_missions") in ctl.calls
    assert ("update", "drive_speed_cap") in ctl.calls
    assert not [c for c in ctl.calls if c[1] in ("work_order_prompt_attack", "permit_robot_tools")]
    assert all(p["status"] == "ACTIVE" and p["enforcementMode"] == "ACTIVE" for p in ctl.policies.values())


def test_deploy_fails_when_a_policy_does_not_become_active():
    ctl = PolicyControl({})
    real_create = ctl.create_policy

    def create(**kwargs):
        result = real_create(**kwargs)
        ctl.policies[result["policyId"]].update(status="CREATE_FAILED", statusReasons=["bad"])
        return result

    ctl.create_policy = create
    with pytest.raises(RuntimeError, match="CREATE_FAILED"):
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("create", "permit_robot_tools") not in ctl.calls


def test_a_failing_forbid_on_redeploy_removes_the_permit():
    statements = deploy.policy_statements(ARN)
    active = {"status": "ACTIVE", "enforcementMode": "ACTIVE"}
    ctl = PolicyControl({
        "p-permit": {"name": "permit_robot_tools", "definition": {"policy": {"statement": statements["permit_robot_tools"]}}, **active},
        "p-door": {"name": "no_door_open_from_missions", "definition": {"policy": {"statement": "old"}}, **active},
    })
    real_update = ctl.update_policy

    def update(**kwargs):
        real_update(**kwargs)
        ctl.policies[kwargs["policyId"]]["status"] = "UPDATE_FAILED"

    ctl.update_policy = update
    with pytest.raises(RuntimeError, match="UPDATE_FAILED"):
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("delete", "permit_robot_tools") in ctl.calls
    assert not any(p["name"] == "permit_robot_tools" for p in ctl.policies.values())


def test_an_update_is_in_force_only_once_its_statement_lands():
    statements = deploy.policy_statements(ARN)
    ctl = PolicyControl({"p-door": {"name": "no_door_open_from_missions", "status": "ACTIVE", "enforcementMode": "ACTIVE",
                                    "definition": {"policy": {"statement": "old"}}}})
    reads = {"n": 0}
    real_get = ctl.get_policy

    def update(**kwargs):
        ctl.calls.append(("update", "no_door_open_from_missions"))
        ctl.pending = kwargs["definition"]

    def get(policyEngineId, policyId):
        policy = real_get(policyEngineId, policyId)
        if getattr(ctl, "pending", None) is not None and policyId == "p-door":
            reads["n"] += 1
            if reads["n"] == 3:  # the update lands on the third read after it was made
                policy["definition"] = ctl.pending
        return policy

    ctl.update_policy, ctl.get_policy = update, get
    with mock.patch.object(resources.time, "sleep"):
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ctl.policies["p-door"]["definition"]["policy"]["statement"] == statements["no_door_open_from_missions"]
    assert reads["n"] >= 3


def test_a_removed_policy_is_deleted_only_after_the_others_are_in_force():
    ctl = PolicyControl({"p-old": {"name": "old_forbid", "status": "ACTIVE", "enforcementMode": "ACTIVE",
                                   "definition": {"policy": {"statement": "forbid (principal, action, resource);"}}}})
    deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ctl.calls[-1] == ("delete", "old_forbid")


def test_policy_effect_skips_comments_and_annotations():
    assert deploy.policy_effect('// note\n@id("x")\nforbid (\n  principal,') == "forbid"
    assert deploy.policy_order({"b": "permit (principal, action, resource);", "a": '@id("a")\nforbid (principal, action, resource);'}) == ["a", "b"]


def _policy(name, statement, **state):
    return {"name": name, "definition": {"policy": {"statement": statement}}, "status": "ACTIVE",
            "enforcementMode": "ACTIVE", **state}


def _failing_updates(ctl):
    real_update = ctl.update_policy

    def update(**kwargs):
        real_update(**kwargs)
        ctl.policies[kwargs["policyId"]]["status"] = "UPDATE_FAILED"

    ctl.update_policy = update


def test_a_renamed_permit_is_withdrawn_when_a_forbid_fails():
    ctl = PolicyControl({
        "p-old": _policy("old_permit", "permit (principal, action, resource);"),
        "p-door": _policy("no_door_open_from_missions", "old"),
    })
    _failing_updates(ctl)
    with pytest.raises(RuntimeError, match="UPDATE_FAILED"):
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("delete", "old_permit") in ctl.calls


def test_a_permit_that_cannot_be_deleted_is_reported_and_the_rest_are_still_tried(capsys):
    ctl = PolicyControl({
        "p-a": _policy("permit_a", "permit (principal, action, resource);"),
        "p-b": _policy("permit_b", "permit (principal, action, resource);"),
        "p-door": _policy("no_door_open_from_missions", "old"),
    })
    _failing_updates(ctl)
    real_delete = ctl.delete_policy

    def delete(policyEngineId, policyId):
        if policyId == "p-a":
            raise ClientError({"Error": {"Code": "ConflictException", "Message": "busy"}}, "DeletePolicy")
        real_delete(policyEngineId, policyId)

    ctl.delete_policy = delete
    with pytest.raises(RuntimeError, match="UPDATE_FAILED"):  # the forbid's error, not the deletion's
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("delete", "permit_b") in ctl.calls
    assert "PERMIT MAY STILL BE IN FORCE: permit_a" in capsys.readouterr().out


def test_an_interrupt_while_a_forbid_waits_withdraws_the_permit():
    statements = deploy.policy_statements(ARN)
    ctl = PolicyControl({
        "p-permit": _policy("permit_robot_tools", statements["permit_robot_tools"]),
        "p-door": _policy("no_door_open_from_missions", "old"),
    })
    with mock.patch.object(deploy, "_wait_in_force", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("delete", "permit_robot_tools") in ctl.calls


def test_a_policy_left_deleting_is_recreated_once_it_is_gone():
    statements = deploy.policy_statements(ARN)
    ctl = PolicyControl({"p-door": _policy("no_door_open_from_missions", statements["no_door_open_from_missions"],
                                           status="DELETING")})
    real_get = ctl.get_policy
    reads = {"n": 0}

    def get(policyEngineId, policyId):
        if policyId == "p-door":
            reads["n"] += 1
            if reads["n"] == 2:
                ctl.policies.pop("p-door")
        return real_get(policyEngineId, policyId)

    ctl.get_policy = get
    with mock.patch.object(resources.time, "sleep"):
        deploy.deploy_policies(ctl, "pe-1", ARN)
    assert ("create", "no_door_open_from_missions") in ctl.calls
    assert ("create", "permit_robot_tools") in ctl.calls
