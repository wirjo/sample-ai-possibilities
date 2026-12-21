#!/usr/bin/env python3
"""Deploy the ZEOS AgentCore Runtime agent.

Creates (idempotently) the ECR repo, the execution role, builds and pushes
the ARM64 container image, and creates (or updates) the AgentCore Runtime
agent. Prints the resulting agentRuntimeArn on success.

Usage:
    AWS_PROFILE=default python3 scripts/deploy.py
    AWS_PROFILE=wirjo-edge AWS_REGION=us-west-2 python3 scripts/deploy.py

Everything here is named/tagged "zeos-agentcore-demo" so it's easy to find
and easy to tear down with scripts/teardown.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
REGION = os.environ.get("AWS_REGION", "us-east-1")
PROFILE = os.environ.get("AWS_PROFILE", "default")
PROJECT = "zeos-agentcore-demo"
AGENT_RUNTIME_NAME = "zeos_agentcore_demo"
ECR_REPO = "zeos-agentcore-demo"
ROLE_NAME = "zeos-agentcore-demo-execution-role"

TAGS = {"project": PROJECT, "owner": "wirjo", "purpose": "aws-x-metacognition-explainer"}


def session() -> boto3.Session:
    return boto3.Session(profile_name=PROFILE, region_name=REGION)


def account_id(sess: boto3.Session) -> str:
    return sess.client("sts").get_caller_identity()["Account"]


def ensure_ecr_repo(sess: boto3.Session) -> str:
    ecr = sess.client("ecr")
    try:
        resp = ecr.describe_repositories(repositoryNames=[ECR_REPO])
        uri = resp["repositories"][0]["repositoryUri"]
        print(f"[ecr] repo exists: {uri}")
        return uri
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "RepositoryNotFoundException":
            raise
    resp = ecr.create_repository(
        repositoryName=ECR_REPO,
        tags=[{"Key": k, "Value": v} for k, v in TAGS.items()],
    )
    uri = resp["repository"]["repositoryUri"]
    print(f"[ecr] created repo: {uri}")
    return uri


def ensure_execution_role(sess: boto3.Session, acct: str) -> str:
    iam = sess.client("iam")
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AssumeRolePolicy",
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": acct},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{REGION}:{acct}:*"},
                },
            }
        ],
    }
    exec_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ECRImageAccess",
                "Effect": "Allow",
                "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                "Resource": [f"arn:aws:ecr:{REGION}:{acct}:repository/*"],
            },
            {
                "Sid": "ECRTokenAccess",
                "Effect": "Allow",
                "Action": ["ecr:GetAuthorizationToken"],
                "Resource": "*",
            },
            {
                "Sid": "Logs",
                "Effect": "Allow",
                "Action": [
                    "logs:DescribeLogStreams",
                    "logs:CreateLogGroup",
                    "logs:DescribeLogGroups",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:PutResourcePolicy",
                ],
                "Resource": [
                    f"arn:aws:logs:{REGION}:{acct}:log-group:/aws/bedrock-agentcore/runtimes/*"
                ],
            },
            {
                "Sid": "Xray",
                "Effect": "Allow",
                "Action": [
                    "xray:PutTraceSegments",
                    "xray:PutTelemetryRecords",
                    "xray:GetSamplingRules",
                    "xray:GetSamplingTargets",
                ],
                "Resource": ["*"],
            },
            {
                "Sid": "CwMetrics",
                "Effect": "Allow",
                "Resource": "*",
                "Action": "cloudwatch:PutMetricData",
                "Condition": {"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
            },
            {
                "Sid": "GetAgentAccessToken",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                ],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{REGION}:{acct}:workload-identity-directory/default",
                    f"arn:aws:bedrock-agentcore:{REGION}:{acct}:workload-identity-directory/default/workload-identity/{AGENT_RUNTIME_NAME}-*",
                ],
            },
            {
                # For the (currently unwired) "bedrock" machine seat -- see
                # src/zeos_agentcore/machines/bedrock_seam.py. Harmless while
                # only machine="scripted" is used.
                "Sid": "BedrockModelInvocation",
                "Effect": "Allow",
                "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                "Resource": [
                    "arn:aws:bedrock:*::foundation-model/*",
                    f"arn:aws:bedrock:{REGION}:{acct}:*",
                ],
            },
        ],
    }

    try:
        role = iam.get_role(RoleName=ROLE_NAME)["Role"]
        print(f"[iam] role exists: {role['Arn']}")
        iam.update_assume_role_policy(
            RoleName=ROLE_NAME, PolicyDocument=json.dumps(trust_policy)
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchEntity":
            raise
        role = iam.create_role(
            RoleName=ROLE_NAME,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            Description="Execution role for the zeos-agentcore-demo AgentCore Runtime agent",
            Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()],
        )["Role"]
        print(f"[iam] created role: {role['Arn']}")

    iam.put_role_policy(
        RoleName=ROLE_NAME,
        PolicyName="zeos-agentcore-demo-execution-policy",
        PolicyDocument=json.dumps(exec_policy),
    )
    print("[iam] execution policy attached")
    # IAM is eventually consistent; give a freshly created role a moment to
    # propagate before AgentCore tries to assume it.
    time.sleep(10)
    return role["Arn"]


def docker_build_and_push(repo_uri: str, sess: boto3.Session) -> str:
    ecr = sess.client("ecr")
    auth = ecr.get_authorization_token()["authorizationData"][0]
    token = auth["authorizationToken"]
    endpoint = auth["proxyEndpoint"]
    import base64

    user, password = base64.b64decode(token).decode().split(":", 1)

    subprocess.run(
        ["docker", "login", "--username", user, "--password-stdin", endpoint],
        input=password.encode(),
        check=True,
    )

    tag = f"{repo_uri}:latest"
    subprocess.run(["docker", "buildx", "create", "--use", "--name", "zeos-agentcore-builder"], check=False)
    subprocess.run(
        [
            "docker",
            "buildx",
            "build",
            "--platform",
            "linux/arm64",
            "-t",
            tag,
            "--push",
            str(ROOT),
        ],
        check=True,
    )
    print(f"[docker] pushed {tag}")
    return tag


def ensure_agent_runtime(sess: boto3.Session, image_uri: str, role_arn: str) -> str:
    client = sess.client("bedrock-agentcore-control")
    try:
        existing = client.list_agent_runtimes()
        match = next(
            (r for r in existing.get("agentRuntimes", []) if r["agentRuntimeName"] == AGENT_RUNTIME_NAME),
            None,
        )
    except ClientError:
        match = None

    if match:
        runtime_id = match["agentRuntimeId"]
        print(f"[agentcore] updating existing runtime {runtime_id}")
        resp = client.update_agent_runtime(
            agentRuntimeId=runtime_id,
            agentRuntimeArtifact={"containerConfiguration": {"containerUri": image_uri}},
            roleArn=role_arn,
            networkConfiguration={"networkMode": "PUBLIC"},
        )
    else:
        print(f"[agentcore] creating runtime {AGENT_RUNTIME_NAME}")
        resp = client.create_agent_runtime(
            agentRuntimeName=AGENT_RUNTIME_NAME,
            description="ZEOS (a transformer operating system) kernel running inside AgentCore Runtime -- aws-x-metacognition demo",
            agentRuntimeArtifact={"containerConfiguration": {"containerUri": image_uri}},
            networkConfiguration={"networkMode": "PUBLIC"},
            roleArn=role_arn,
            lifecycleConfiguration={"idleRuntimeSessionTimeout": 900, "maxLifetime": 3600},
        )

    arn = resp["agentRuntimeArn"]
    print(f"[agentcore] agentRuntimeArn = {arn}")
    print(f"[agentcore] status = {resp.get('status')}")

    # Poll until READY (or a terminal failure), so the caller gets a usable ARN.
    runtime_id = arn.rsplit("/", 1)[-1]
    for _ in range(60):
        desc = client.get_agent_runtime(agentRuntimeId=runtime_id)
        status = desc["status"]
        print(f"[agentcore] status = {status}")
        if status == "READY":
            break
        if status in ("CREATE_FAILED", "UPDATE_FAILED", "DELETE_FAILED"):
            raise RuntimeError(f"agent runtime entered {status}: {desc}")
        time.sleep(5)
    else:
        print("[agentcore] WARNING: did not observe READY within timeout; check status manually")

    return arn


def main() -> int:
    sess = session()
    acct = account_id(sess)
    print(f"[aws] profile={PROFILE} region={REGION} account={acct}")

    repo_uri = ensure_ecr_repo(sess)
    role_arn = ensure_execution_role(sess, acct)
    image_uri = docker_build_and_push(repo_uri, sess)
    arn = ensure_agent_runtime(sess, image_uri, role_arn)

    print("\n=== DEPLOY COMPLETE ===")
    print(f"region: {REGION}")
    print(f"agentRuntimeArn: {arn}")
    (ROOT / "evidence").mkdir(exist_ok=True)
    (ROOT / "evidence" / "deploy_arn.txt").write_text(f"{arn}\nregion={REGION}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
