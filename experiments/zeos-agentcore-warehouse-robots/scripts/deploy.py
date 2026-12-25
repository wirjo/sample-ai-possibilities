#!/usr/bin/env python3
"""Deploy the sample: simulated robot Lambda, AgentCore Gateway, Policy in AgentCore, Runtime.

Idempotent: run it again after a change and it updates what exists. Every resource that takes
tags is tagged ``project=zeos-agentcore-warehouse-robots``; ``teardown.py`` removes them all,
finding the untagged ones (policies, Gateway targets, log groups) by name.

    python scripts/deploy.py                  # everything (needs Docker for the Runtime image)
    python scripts/deploy.py --skip-runtime   # Lambda, Gateway and policies only

Writes the Gateway URL, Runtime ARN and resource ids to .deploy/outputs.json (git-ignored).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import resources as r  # noqa: E402
from zeos_warehouse.tools import TOOLS  # noqa: E402

POLICIES_DIR = r.ROOT / "policies"
GATEWAY_DESCRIPTION = "Simulated warehouse robot tools, governed by Policy in AgentCore"


def log(step: str, message: str) -> None:
    print(f"[{step}] {message}", flush=True)


def retry(call, *, what: str, attempts: int = 12, delay: float = 5.0, retry_on: tuple[str, ...] = ()) -> Any:
    """IAM is eventually consistent: a role that was just created may not be assumable yet."""
    for attempt in range(attempts):
        try:
            return call()
        except ClientError as exc:
            message = str(exc)
            if attempt == attempts - 1 or not any(s in message for s in retry_on):
                raise
            log("wait", f"{what}: {exc.response['Error']['Code']}, retrying")
            time.sleep(delay)
    raise RuntimeError("unreachable")


def ensure_role(iam, name: str, service: str, account: str, policy: dict[str, Any], description: str) -> str:
    statement: dict[str, Any] = {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}
    if service == "bedrock-agentcore.amazonaws.com":
        statement["Condition"] = {
            "StringEquals": {"aws:SourceAccount": account},
            "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{r.REGION}:{account}:*"},
        }
    trust = json.dumps({"Version": "2012-10-17", "Statement": [statement]})
    try:
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=trust)
        log("iam", f"role exists: {name}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            raise
        arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument=trust, Description=description,
                              Tags=r.tag_list())["Role"]["Arn"]
        log("iam", f"created role: {name}")
    iam.put_role_policy(RoleName=name, PolicyName=f"{name}-policy", PolicyDocument=json.dumps(policy))
    return arn


def deploy_lambda(sess, account: str) -> str:
    iam, lam = sess.client("iam"), sess.client("lambda")
    role = ensure_role(iam, r.LAMBDA_ROLE, "lambda.amazonaws.com", account, {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
            "Resource": f"arn:aws:logs:{r.REGION}:{account}:log-group:/aws/lambda/{r.LAMBDA_FUNCTION}*",
        }],
    }, "Simulated warehouse robot behind AgentCore Gateway")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(r.ROOT / "lambda" / "robot_sim.py", "robot_sim.py")
    code = archive.getvalue()
    try:
        lam.get_function(FunctionName=r.LAMBDA_FUNCTION)
        lam.update_function_code(FunctionName=r.LAMBDA_FUNCTION, ZipFile=code)
        lam.get_waiter("function_updated_v2").wait(FunctionName=r.LAMBDA_FUNCTION)
        lam.update_function_configuration(FunctionName=r.LAMBDA_FUNCTION, Role=role, Handler="robot_sim.handler",
                                          Runtime="python3.12", Timeout=10, MemorySize=128)
        log("lambda", f"updated {r.LAMBDA_FUNCTION}")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        retry(lambda: lam.create_function(
            FunctionName=r.LAMBDA_FUNCTION, Runtime="python3.12", Role=role, Handler="robot_sim.handler",
            Code={"ZipFile": code}, Architectures=["arm64"], Timeout=10, MemorySize=128, Tags=r.TAGS,
            Description="Simulated warehouse robot for the ZEOS + AgentCore sample",
        ), what="create Lambda", retry_on=("assume",))
        log("lambda", f"created {r.LAMBDA_FUNCTION}")
    lam.get_waiter("function_updated_v2").wait(FunctionName=r.LAMBDA_FUNCTION)
    return lam.get_function(FunctionName=r.LAMBDA_FUNCTION)["Configuration"]["FunctionArn"]


def deploy_policy_engine(ctl) -> tuple[str, str]:
    engine = r.find(ctl.list_policy_engines, "policyEngines", "name", r.POLICY_ENGINE)
    if engine is not None:
        log("policy", f"engine exists: {engine['policyEngineId']}")
        return engine["policyEngineId"], engine["policyEngineArn"]
    created = ctl.create_policy_engine(name=r.POLICY_ENGINE, tags=r.TAGS,
                                       description="Cedar policies for the ZEOS warehouse robot Gateway")
    ctl.get_waiter("policy_engine_active").wait(policyEngineId=created["policyEngineId"])
    log("policy", f"created engine: {created['policyEngineId']}")
    return created["policyEngineId"], created["policyEngineArn"]


def deploy_gateway(sess, ctl, account: str, engine_arn: str, lambda_arn: str) -> dict[str, str]:
    iam = sess.client("iam")
    arn_prefix = f"arn:aws:bedrock-agentcore:{r.REGION}:{account}"
    role = ensure_role(iam, r.GATEWAY_ROLE, "bedrock-agentcore.amazonaws.com", account, {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "EvaluatePolicies", "Effect": "Allow",
             "Action": ["bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions"],
             "Resource": [f"{arn_prefix}:gateway/{r.GATEWAY}-*", engine_arn]},
            {"Sid": "ReadPolicyEngine", "Effect": "Allow", "Action": ["bedrock-agentcore:GetPolicyEngine"],
             "Resource": [engine_arn]},
            # Policy in AgentCore calls Amazon Bedrock Guardrails with this role's credentials.
            {"Sid": "GuardrailChecks", "Effect": "Allow", "Action": ["bedrock:InvokeGuardrailChecks"], "Resource": "*"},
            {"Sid": "InvokeRobot", "Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [lambda_arn]},
            {"Sid": "GatewayWorkloadIdentity", "Effect": "Allow", "Action": ["bedrock-agentcore:GetWorkloadAccessToken"],
             "Resource": [f"{arn_prefix}:workload-identity-directory/default",
                          f"{arn_prefix}:workload-identity-directory/default/workload-identity/{r.GATEWAY}-*"]},
        ],
    }, "AgentCore Gateway role for the ZEOS warehouse robot tools")

    policy_engine = {"arn": engine_arn, "mode": "ENFORCE"}
    gateway = r.find(ctl.list_gateways, "items", "name", r.GATEWAY)
    if gateway is None:
        gateway = retry(lambda: ctl.create_gateway(
            name=r.GATEWAY, roleArn=role, protocolType="MCP", authorizerType="AWS_IAM",
            description=GATEWAY_DESCRIPTION,
            policyEngineConfiguration=policy_engine,
            # DEBUG returns the denying policy's name to the caller, which the demo journals.
            exceptionLevel="DEBUG", tags=r.TAGS,
        ), what="create Gateway", retry_on=("Access denied", "AccessDenied"), delay=10)
        log("gateway", f"created {gateway['gatewayId']}")
    gateway_id = gateway["gatewayId"]
    described = wait_for_gateway(ctl, gateway_id)
    if described.get("policyEngineConfiguration") != policy_engine or described.get("exceptionLevel") != "DEBUG":
        # An existing Gateway is brought back to the policy engine and mode this sample needs.
        ctl.update_gateway(gatewayIdentifier=gateway_id, name=r.GATEWAY, roleArn=role, protocolType="MCP",
                           authorizerType="AWS_IAM", description=GATEWAY_DESCRIPTION,
                           policyEngineConfiguration=policy_engine, exceptionLevel="DEBUG")
        log("gateway", "updated policy engine and exception level")
        described = wait_for_gateway(ctl, gateway_id)

    existing = {t["name"]: t["targetId"] for t in r.paged(ctl.list_gateway_targets, "items", gatewayIdentifier=gateway_id)}
    for name, tools in TOOLS.items():
        config = {"mcp": {"lambda": {"lambdaArn": lambda_arn, "toolSchema": {"inlinePayload": tools}}}}
        credentials = [{"credentialProviderType": "GATEWAY_IAM_ROLE"}]
        if name in existing:
            ctl.update_gateway_target(gatewayIdentifier=gateway_id, targetId=existing[name], name=name,
                                      targetConfiguration=config, credentialProviderConfigurations=credentials)
        else:
            ctl.create_gateway_target(gatewayIdentifier=gateway_id, name=name, description=f"simulated robot: {name}",
                                      targetConfiguration=config, credentialProviderConfigurations=credentials)
        log("gateway", f"target {name}: {', '.join(t['name'] for t in tools)}")
    def targets_ready() -> bool:
        targets = list(r.paged(ctl.list_gateway_targets, "items", gatewayIdentifier=gateway_id))
        if any(t["status"] == "FAILED" for t in targets):
            raise RuntimeError(f"a Gateway target failed: {targets}")
        return {t["name"] for t in targets} >= set(TOOLS) and all(t["status"] == "READY" for t in targets)

    r.wait_for(targets_ready, "the Gateway targets to be READY")
    return {"gateway_id": gateway_id, "gateway_arn": described["gatewayArn"], "gateway_url": described["gatewayUrl"]}


def wait_for_gateway(ctl, gateway_id: str) -> dict[str, Any]:
    described: dict[str, Any] = {}

    def settled() -> bool:
        described.update(ctl.get_gateway(gatewayIdentifier=gateway_id))
        return described["status"] in ("READY", "FAILED")

    r.wait_for(settled, "the Gateway to be READY")
    if described["status"] != "READY":
        raise RuntimeError(f"Gateway is {described['status']}: {described.get('statusReasons')}")
    return described


def policy_statements(gateway_arn: str) -> dict[str, str]:
    return {
        path.stem: path.read_text(encoding="utf-8").replace("__GATEWAY_ARN__", gateway_arn)
        for path in sorted(POLICIES_DIR.glob("*.cedar"))
    }


def policy_effect(statement: str) -> str:
    """``permit`` or ``forbid``: the first word of the first line that is code, not a
    comment or an ``@annotation``."""
    code = (line.strip() for line in statement.splitlines())
    first = next((line for line in code if line and not line.startswith(("//", "@"))), "")
    return first.split("(")[0].strip()


def policy_order(statements: dict[str, str]) -> list[str]:
    """Policy names with every ``permit`` last, so a permit is only put in force once
    every forbid it depends on is active."""
    return sorted(statements, key=lambda name: (policy_effect(statements[name]) == "permit", name))


def _statement(policy: dict) -> str | None:
    definition = policy.get("definition", {})
    return (definition.get("policy") or definition.get("cedar") or {}).get("statement")


SETTLING = ("CREATING", "UPDATING", "DELETING")


def _settle(ctl, engine_id: str, policy_id: str) -> dict:
    """Wait out a create, update or delete left running (for example by an interrupted
    deploy). A policy whose deletion finished comes back as ``{"status": "GONE"}``."""
    state: dict = {}

    def settled() -> bool:
        try:
            state.update(ctl.get_policy(policyEngineId=engine_id, policyId=policy_id))
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            state.clear()
            state["status"] = "GONE"
        return state.get("status") not in SETTLING

    r.wait_for(settled, f"policy {policy_id} to settle", delay=2.0)
    return state


def _wait_in_force(ctl, engine_id: str, policy_id: str, name: str, statement: str) -> None:
    """Wait until the policy is ACTIVE, enforced, and holds ``statement``. Checking the
    statement matters after an update: until it lands, GetPolicy still shows the old,
    ACTIVE version."""

    def in_force() -> bool:
        policy = ctl.get_policy(policyEngineId=engine_id, policyId=policy_id)
        status = policy.get("status")
        if status in ("CREATE_FAILED", "UPDATE_FAILED", "DELETE_FAILED"):
            raise RuntimeError(f"policy {name} is {status}: {policy.get('statusReasons')}")
        return status == "ACTIVE" and policy.get("enforcementMode") == "ACTIVE" and _statement(policy) == statement

    r.wait_for(in_force, f"policy {name} to be in force", delay=2.0)


def _delete_policy(ctl, engine_id: str, policy_id: str) -> None:
    ctl.delete_policy(policyEngineId=engine_id, policyId=policy_id)
    ctl.get_waiter("policy_deleted").wait(policyEngineId=engine_id, policyId=policy_id)


def _put_policy(ctl, engine_id: str, name: str, statement: str, policy_id: str | None) -> str:
    """Create or repair one policy and return its id once it is in force."""
    definition = {"policy": {"statement": statement}}
    if policy_id is not None:
        current = _settle(ctl, engine_id, policy_id)
        if current.get("status") == "GONE":
            policy_id = None
        elif current.get("status") in ("CREATE_FAILED", "DELETE_FAILED"):
            # A policy that never became active cannot be updated into force: start again.
            _delete_policy(ctl, engine_id, policy_id)
            log("policy", f"{name}: deleted ({current.get('status')})")
            policy_id = None
        elif (current.get("status") == "ACTIVE" and current.get("enforcementMode") == "ACTIVE"
              and _statement(current) == statement):
            log("policy", f"{name}: unchanged")
            return policy_id
        else:
            # A changed statement, a failed update, or enforcement left in log-only mode.
            ctl.update_policy(policyEngineId=engine_id, policyId=policy_id, definition=definition,
                              validationMode="IGNORE_ALL_FINDINGS", enforcementMode="ACTIVE")
    if policy_id is None:
        # Validation is told to ignore findings: it cannot see inside a guardrail
        # condition, so it reports the guardrail forbid as overly restrictive.
        policy_id = ctl.create_policy(policyEngineId=engine_id, name=name, definition=definition,
                                      validationMode="IGNORE_ALL_FINDINGS", enforcementMode="ACTIVE")["policyId"]
    _wait_in_force(ctl, engine_id, policy_id, name, statement)
    log("policy", f"{name}: active")
    return policy_id


def _withdraw_permits(ctl, engine_id: str, existing: dict[str, str], failed: str) -> None:
    """Delete every permit in the engine, judged by its live statement so a permit whose
    .cedar file was renamed or removed is caught too. Each deletion is tried on its own,
    and any permit that may still be in force is reported loudly."""
    for name, policy_id in existing.items():
        try:
            current = _settle(ctl, engine_id, policy_id)
            if current.get("status") == "GONE" or policy_effect(_statement(current) or "") != "permit":
                continue
            _delete_policy(ctl, engine_id, policy_id)
            log("policy", f"{name}: deleted, because {failed} is not in force (the Gateway now denies every call)")
        except BaseException as exc:  # noqa: BLE001 - keep withdrawing the others, then report
            log("policy", f"PERMIT MAY STILL BE IN FORCE: {name} ({exc!r}); delete it by hand")


def deploy_policies(ctl, engine_id: str, gateway_arn: str) -> None:
    """Put every policy in policies/ in force, forbids before permits.

    If a forbid cannot be put in force, for any reason including an interrupt, every
    permit in the engine is deleted before the error is re-raised, so the Gateway falls
    back to Policy in AgentCore's default deny rather than allowing calls that forbid was
    meant to stop. A permit that cannot be deleted is reported by name. Policies whose
    .cedar file was removed are deleted last, once their replacements are in force.
    """
    existing = {p["name"]: p["policyId"] for p in r.paged(ctl.list_policies, "policies", policyEngineId=engine_id)}
    statements = policy_statements(gateway_arn)
    for name in policy_order(statements):
        try:
            existing[name] = _put_policy(ctl, engine_id, name, statements[name], existing.get(name))
        except BaseException:
            if policy_effect(statements[name]) != "permit":
                _withdraw_permits(ctl, engine_id, existing, name)
            raise
    for name in sorted(set(existing) - set(statements)):
        # A .cedar file was removed: its policy must not stay in force.
        _delete_policy(ctl, engine_id, existing[name])
        log("policy", f"{name}: deleted (no longer in policies/)")


def ensure_ecr(sess) -> str:
    ecr = sess.client("ecr")
    try:
        return ecr.describe_repositories(repositoryNames=[r.ECR_REPO])["repositories"][0]["repositoryUri"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "RepositoryNotFoundException":
            raise
    uri = ecr.create_repository(repositoryName=r.ECR_REPO, tags=r.tag_list(),
                                imageScanningConfiguration={"scanOnPush": True})["repository"]["repositoryUri"]
    log("ecr", f"created {r.ECR_REPO}")
    return uri


def build_and_push(sess, repo_uri: str) -> str:
    auth = sess.client("ecr").get_authorization_token()["authorizationData"][0]
    user, password = base64.b64decode(auth["authorizationToken"]).decode().split(":", 1)
    subprocess.run(["docker", "login", "--username", user, "--password-stdin", auth["proxyEndpoint"]],
                   input=password.encode(), check=True, capture_output=True)
    tag = f"{repo_uri}:{time.strftime('%Y%m%d%H%M%S')}"
    # AgentCore Runtime runs ARM64 containers.
    subprocess.run(["docker", "buildx", "build", "--platform", "linux/arm64", "--provenance=false",
                    "-t", tag, "--push", str(r.ROOT)], check=True)
    log("docker", f"pushed {tag}")
    return tag


def runtime_role(sess, account: str, gateway_arn: str) -> str:
    return ensure_role(sess.client("iam"), r.RUNTIME_ROLE, "bedrock-agentcore.amazonaws.com", account, {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "PullImage", "Effect": "Allow", "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
             "Resource": [f"arn:aws:ecr:{r.REGION}:{account}:repository/{r.ECR_REPO}"]},
            {"Sid": "EcrToken", "Effect": "Allow", "Action": ["ecr:GetAuthorizationToken"], "Resource": "*"},
            {"Sid": "Logs", "Effect": "Allow",
             "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
             "Resource": [f"arn:aws:logs:{r.REGION}:{account}:log-group:/aws/bedrock-agentcore/runtimes/*"]},
            {"Sid": "DescribeLogGroups", "Effect": "Allow", "Action": ["logs:DescribeLogGroups"],
             "Resource": [f"arn:aws:logs:{r.REGION}:{account}:log-group:*"]},
            {"Sid": "Traces", "Effect": "Allow",
             "Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules",
                        "xray:GetSamplingTargets"], "Resource": "*"},
            {"Sid": "Metrics", "Effect": "Allow", "Action": "cloudwatch:PutMetricData", "Resource": "*",
             "Condition": {"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}}},
            {"Sid": "WorkloadIdentity", "Effect": "Allow",
             "Action": ["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                        "bedrock-agentcore:GetWorkloadAccessTokenForUserId"],
             "Resource": [f"arn:aws:bedrock-agentcore:{r.REGION}:{account}:workload-identity-directory/default",
                          f"arn:aws:bedrock-agentcore:{r.REGION}:{account}:workload-identity-directory/default/workload-identity/{r.RUNTIME}-*"]},
            # The planner seat: Claude through a US cross-region inference profile.
            {"Sid": "InvokeClaude", "Effect": "Allow",
             "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
             "Resource": ["arn:aws:bedrock:*::foundation-model/anthropic.*",
                          f"arn:aws:bedrock:*:{account}:inference-profile/*.anthropic.*"]},
            # Every actuation goes through the Gateway, as this role.
            {"Sid": "CallRobotTools", "Effect": "Allow", "Action": ["bedrock-agentcore:InvokeGateway"],
             "Resource": [gateway_arn]},
        ],
    }, "AgentCore Runtime role for ZEOS warehouse missions")


def deploy_runtime(sess, ctl, image: str, role_arn: str, gateway_url: str) -> str:
    env = {"ZEOS_GATEWAY_URL": gateway_url, "OTEL_SERVICE_NAME": "zeos-warehouse-robots"}
    common = {
        "agentRuntimeArtifact": {"containerConfiguration": {"containerUri": image}},
        "roleArn": role_arn,
        "networkConfiguration": {"networkMode": "PUBLIC"},
        "environmentVariables": env,
        # Sessions end after 5 idle minutes, and after 30 minutes in any case.
        "lifecycleConfiguration": {"idleRuntimeSessionTimeout": 300, "maxLifetime": 1800},
    }
    match = r.find(ctl.list_agent_runtimes, "agentRuntimes", "agentRuntimeName", r.RUNTIME)
    if match:
        response = ctl.update_agent_runtime(agentRuntimeId=match["agentRuntimeId"], **common)
        log("runtime", f"updating {match['agentRuntimeId']}")
    else:
        response = retry(lambda: ctl.create_agent_runtime(
            agentRuntimeName=r.RUNTIME, description="ZEOS kernel running warehouse robot missions",
            tags=r.TAGS, **common,
        ), what="create Runtime", retry_on=("assume", "AccessDenied", "role"), delay=10)
        log("runtime", f"creating {response['agentRuntimeId']}")
    runtime_id = response["agentRuntimeId"]

    def ready() -> bool:
        status = ctl.get_agent_runtime(agentRuntimeId=runtime_id)["status"]
        if status.endswith("FAILED"):
            raise RuntimeError(f"Runtime is {status}")
        return status == "READY"

    r.wait_for(ready, "the Runtime to be READY", attempts=90)
    log("runtime", f"READY: {runtime_id}")
    return response["agentRuntimeArn"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--skip-runtime", action="store_true", help="deploy only the Lambda, Gateway and policies")
    args = parser.parse_args()

    previous = json.loads(r.OUTPUTS.read_text()) if r.OUTPUTS.is_file() else {}
    if previous.get("region", r.REGION) != r.REGION:
        # IAM role names are global, so a second Region would take over the first one's roles.
        print(f"already deployed to {previous['region']}; run teardown.py there first, or set AWS_REGION={previous['region']}",
              file=sys.stderr)
        return 1

    # The Region is recorded before anything is created, so a deploy that fails part way
    # still leaves the wrong-Region guard here and in teardown.py something to check.
    r.OUTPUTS.parent.mkdir(exist_ok=True)
    r.OUTPUTS.write_text(json.dumps({**previous, "region": r.REGION}, indent=2) + "\n")

    sess = r.session()
    account = sess.client("sts").get_caller_identity()["Account"]
    ctl = sess.client("bedrock-agentcore-control")
    log("aws", f"region {r.REGION}")

    lambda_arn = deploy_lambda(sess, account)
    engine_id, engine_arn = deploy_policy_engine(ctl)
    gateway = deploy_gateway(sess, ctl, account, engine_arn, lambda_arn)
    deploy_policies(ctl, engine_id, gateway["gateway_arn"])
    outputs: dict[str, Any] = {"region": r.REGION, "policy_engine_id": engine_id, **gateway}

    if not args.skip_runtime:
        repo = ensure_ecr(sess)
        role = runtime_role(sess, account, gateway["gateway_arn"])
        image = build_and_push(sess, repo)
        outputs["runtime_arn"] = deploy_runtime(sess, ctl, image, role, gateway["gateway_url"])

    r.OUTPUTS.write_text(json.dumps({**previous, **outputs}, indent=2) + "\n")
    log("done", f"outputs written to {r.OUTPUTS.relative_to(r.ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
