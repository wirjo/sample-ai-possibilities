#!/usr/bin/env python3
"""Remove everything deploy.py created. A dry run unless you pass --yes.

    python scripts/teardown.py          # list what would be deleted
    python scripts/teardown.py --yes    # delete it

Resources are found by the names in resources.py. Deleting in dependency order:
Runtime, ECR repository, Runtime role; Gateway targets, Gateway, policies, policy
engine, Gateway role; Lambda, Lambda role; then the log groups they wrote.

Exits non-zero, and keeps .deploy/outputs.json, if any step failed. Running it again
retries what is left.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from botocore.exceptions import ClientError, WaiterError

sys.path.insert(0, str(Path(__file__).resolve().parent))

import resources as r  # noqa: E402

GONE = ("ResourceNotFoundException", "NoSuchEntity", "RepositoryNotFoundException", "NotFoundException")


class Plan:
    def __init__(self, apply: bool) -> None:
        self.apply = apply
        self.count = 0
        self.failed: list[str] = []

    def step(self, what: str, action: Callable[[], object]) -> None:
        self.count += 1
        if not self.apply:
            print(f"would delete  {what}")
            return
        try:
            action()
            print(f"deleted       {what}")
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in GONE:
                print(f"already gone  {what}")
            else:
                self.fail(what, code)
        except (WaiterError, TimeoutError) as exc:
            self.fail(what, str(exc))

    def fail(self, what: str, why: str) -> None:
        self.failed.append(what)
        print(f"FAILED        {what} ({why})")


def wait_until_gone(get: Callable[[], object], what: str, attempts: int = 60) -> None:
    def gone() -> bool:
        try:
            get()
        except ClientError as exc:
            if exc.response["Error"]["Code"] in GONE:
                return True
            raise
        return False

    r.wait_for(gone, f"{what} to be deleted", attempts=attempts)


def delete_role(iam, name: str) -> None:
    for page in iam.get_paginator("list_role_policies").paginate(RoleName=name):
        for policy in page["PolicyNames"]:
            iam.delete_role_policy(RoleName=name, PolicyName=policy)
    iam.delete_role(RoleName=name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--yes", action="store_true", help="really delete (default: dry run)")
    args = parser.parse_args()
    plan = Plan(apply=args.yes)

    outputs = json.loads(r.OUTPUTS.read_text()) if r.OUTPUTS.is_file() else {}
    if outputs.get("region", r.REGION) != r.REGION:
        # IAM role names are global: tearing down from the wrong Region would delete the
        # roles and leave everything else running.
        print(f"the sample is deployed to {outputs['region']}; set AWS_REGION={outputs['region']}", file=sys.stderr)
        return 1

    sess = r.session()
    ctl = sess.client("bedrock-agentcore-control")
    iam, lam, ecr, logs = sess.client("iam"), sess.client("lambda"), sess.client("ecr"), sess.client("logs")
    # Found by prefix, so a rerun after the Runtime is gone still finds its log group.
    log_groups = [f"/aws/lambda/{r.LAMBDA_FUNCTION}"] + [
        g["logGroupName"]
        for g in r.paged(logs.describe_log_groups, "logGroups", logGroupNamePrefix=f"/aws/bedrock-agentcore/runtimes/{r.RUNTIME}-")
    ]

    runtime = r.find(ctl.list_agent_runtimes, "agentRuntimes", "agentRuntimeName", r.RUNTIME)
    if runtime:
        runtime_id = runtime["agentRuntimeId"]

        def delete_runtime() -> None:
            ctl.delete_agent_runtime(agentRuntimeId=runtime_id)
            wait_until_gone(lambda: ctl.get_agent_runtime(agentRuntimeId=runtime_id), "the Runtime")

        plan.step(f"AgentCore Runtime {r.RUNTIME} ({runtime_id})", delete_runtime)
    plan.step(f"ECR repository {r.ECR_REPO} and its images", lambda: ecr.delete_repository(repositoryName=r.ECR_REPO, force=True))
    plan.step(f"IAM role {r.RUNTIME_ROLE}", lambda: delete_role(iam, r.RUNTIME_ROLE))

    gateway = r.find(ctl.list_gateways, "items", "name", r.GATEWAY)
    if gateway:
        gateway_id = gateway["gatewayId"]
        for target in list(r.paged(ctl.list_gateway_targets, "items", gatewayIdentifier=gateway_id)):
            target_id = target["targetId"]

            def delete_target(target_id: str = target_id) -> None:
                ctl.delete_gateway_target(gatewayIdentifier=gateway_id, targetId=target_id)
                wait_until_gone(lambda: ctl.get_gateway_target(gatewayIdentifier=gateway_id, targetId=target_id),
                                f"Gateway target {target_id}")

            plan.step(f"Gateway target {target['name']}", delete_target)

        def delete_gateway() -> None:
            ctl.delete_gateway(gatewayIdentifier=gateway_id)
            wait_until_gone(lambda: ctl.get_gateway(gatewayIdentifier=gateway_id), "the Gateway")

        plan.step(f"AgentCore Gateway {r.GATEWAY} ({gateway_id})", delete_gateway)

    engine = r.find(ctl.list_policy_engines, "policyEngines", "name", r.POLICY_ENGINE)
    if engine:
        engine_id = engine["policyEngineId"]
        for policy in list(r.paged(ctl.list_policies, "policies", policyEngineId=engine_id)):
            policy_id = policy["policyId"]

            def delete_policy(policy_id: str = policy_id) -> None:
                ctl.delete_policy(policyEngineId=engine_id, policyId=policy_id)
                ctl.get_waiter("policy_deleted").wait(policyEngineId=engine_id, policyId=policy_id)

            plan.step(f"policy {policy['name']}", delete_policy)

        def delete_engine() -> None:
            ctl.delete_policy_engine(policyEngineId=engine_id)
            ctl.get_waiter("policy_engine_deleted").wait(policyEngineId=engine_id)

        plan.step(f"policy engine {r.POLICY_ENGINE} ({engine_id})", delete_engine)
    plan.step(f"IAM role {r.GATEWAY_ROLE}", lambda: delete_role(iam, r.GATEWAY_ROLE))

    plan.step(f"Lambda function {r.LAMBDA_FUNCTION}", lambda: lam.delete_function(FunctionName=r.LAMBDA_FUNCTION))
    plan.step(f"IAM role {r.LAMBDA_ROLE}", lambda: delete_role(iam, r.LAMBDA_ROLE))
    for group in log_groups:
        plan.step(f"log group {group}", lambda group=group: logs.delete_log_group(logGroupName=group))

    if not plan.apply:
        print(f"\ndry run: {plan.count} steps. Pass --yes to delete.")
        return 0
    if plan.failed:
        print(f"\n{len(plan.failed)} step(s) failed; run teardown.py --yes again to retry them.")
        return 1
    if r.OUTPUTS.is_file():
        r.OUTPUTS.unlink()
    print("\nteardown complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
