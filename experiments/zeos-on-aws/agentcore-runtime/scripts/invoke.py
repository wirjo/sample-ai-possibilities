#!/usr/bin/env python3
"""Invoke the deployed ZEOS AgentCore Runtime agent and print the response.

Usage:
    python3 scripts/invoke.py
    python3 scripts/invoke.py --machine bedrock --stream
    python3 scripts/invoke.py --arn arn:aws:bedrock-agentcore:... --save evidence/invoke_out.json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
REGION = os.environ.get("AWS_REGION", "us-east-1")
PROFILE = os.environ.get("AWS_PROFILE", "default")


def default_arn() -> str | None:
    f = ROOT / "evidence" / "deploy_arn.txt"
    if f.is_file():
        return f.read_text().splitlines()[0].strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arn", default=default_arn())
    parser.add_argument("--case", default="edge_patrol")
    parser.add_argument("--machine", default="scripted", choices=("scripted", "bedrock"))
    parser.add_argument("--max-ticks", type=int, default=64)
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--save", default=None, help="write the (trimmed) response here as JSON")
    args = parser.parse_args()

    if not args.arn:
        print("no --arn given and no evidence/deploy_arn.txt found; run deploy.py first", file=sys.stderr)
        return 1

    sess = boto3.Session(profile_name=PROFILE, region_name=REGION)
    client = sess.client("bedrock-agentcore")

    payload = json.dumps(
        {"case": args.case, "machine": args.machine, "max_ticks": args.max_ticks, "stream": args.stream}
    )
    # InvokeAgentRuntime requires a session id of at least 33 characters.
    session_id = f"zeos-agentcore-demo-{secrets.token_hex(16)}"

    response = client.invoke_agent_runtime(
        agentRuntimeArn=args.arn,
        runtimeSessionId=session_id,
        payload=payload,
        qualifier="DEFAULT",
    )

    content_type = response.get("contentType", "")
    body = response["response"].read()

    if "text/event-stream" in content_type:
        text = body.decode("utf-8")
        print(text)
        result: object = {"raw_sse": text}
    else:
        result = json.loads(body)
        print(json.dumps(result, indent=2)[:4000])

    if args.save:
        out_path = Path(args.save)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(result, dict) and "journal" in result and isinstance(result["journal"], list):
            trimmed = dict(result)
            lines = trimmed["journal"]
            if len(lines) > 20:
                trimmed["journal"] = lines[:20] + [f"... ({len(lines) - 20} more lines, trimmed for evidence)"]
            out_path.write_text(json.dumps(trimmed, indent=2))
        else:
            out_path.write_text(json.dumps(result, indent=2)[:8000])
        print(f"\n[saved] {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
