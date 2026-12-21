#!/usr/bin/env python3
"""Tear down everything scripts/deploy.py created for zeos-agentcore-demo.

Usage:
    python3 scripts/teardown.py            # delete the agent runtime + role + ECR repo
    python3 scripts/teardown.py --keep-ecr # leave the image/repo (cheap; idle cost ~0)
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import boto3
from botocore.exceptions import ClientError

REGION = os.environ.get("AWS_REGION", "us-east-1")
PROFILE = os.environ.get("AWS_PROFILE", "default")
AGENT_RUNTIME_NAME = "zeos_agentcore_demo"
ECR_REPO = "zeos-agentcore-demo"
ROLE_NAME = "zeos-agentcore-demo-execution-role"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep-ecr", action="store_true")
    parser.add_argument("--keep-role", action="store_true")
    args = parser.parse_args()

    sess = boto3.Session(profile_name=PROFILE, region_name=REGION)

    control = sess.client("bedrock-agentcore-control")
    try:
        runtimes = control.list_agent_runtimes().get("agentRuntimes", [])
        match = next((r for r in runtimes if r["agentRuntimeName"] == AGENT_RUNTIME_NAME), None)
        if match:
            runtime_id = match["agentRuntimeId"]
            print(f"[agentcore] deleting runtime {runtime_id}")
            control.delete_agent_runtime(agentRuntimeId=runtime_id)
            for _ in range(30):
                try:
                    control.get_agent_runtime(agentRuntimeId=runtime_id)
                except ClientError as exc:
                    if exc.response["Error"]["Code"] in ("ResourceNotFoundException", "ValidationException"):
                        print("[agentcore] deleted")
                        break
                    raise
                time.sleep(5)
        else:
            print("[agentcore] no matching runtime found (already deleted?)")
    except ClientError as exc:
        print(f"[agentcore] {exc}")

    if not args.keep_role:
        iam = sess.client("iam")
        try:
            iam.delete_role_policy(RoleName=ROLE_NAME, PolicyName="zeos-agentcore-demo-execution-policy")
        except ClientError as exc:
            print(f"[iam] inline policy: {exc}")
        try:
            iam.delete_role(RoleName=ROLE_NAME)
            print(f"[iam] deleted role {ROLE_NAME}")
        except ClientError as exc:
            print(f"[iam] role: {exc}")

    if not args.keep_ecr:
        ecr = sess.client("ecr")
        try:
            ecr.delete_repository(repositoryName=ECR_REPO, force=True)
            print(f"[ecr] deleted repo {ECR_REPO}")
        except ClientError as exc:
            print(f"[ecr] {exc}")

    print("\nteardown complete (or already clean).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
