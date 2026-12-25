#!/usr/bin/env python3
"""Run one mission in the deployed AgentCore Runtime and print what happened.

    python scripts/invoke.py                          # scripted planner
    python scripts/invoke.py --machine bedrock        # Claude on Amazon Bedrock plans
    python scripts/invoke.py --variant misgranted     # the planner wrongly holds the door
    python scripts/invoke.py --save run.json          # also keep the full response
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path

from botocore.config import Config

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import resources as r  # noqa: E402
from zeos_warehouse.cli import print_outcome  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--machine", choices=("scripted", "bedrock"), default="scripted")
    parser.add_argument("--variant", choices=("misgranted",), default=None)
    parser.add_argument("--model", default=None, help="Bedrock inference profile id")
    parser.add_argument("--save", type=Path, default=None)
    args = parser.parse_args()

    outputs = json.loads(r.OUTPUTS.read_text()) if r.OUTPUTS.is_file() else {}
    if "runtime_arn" not in outputs:
        print("no runtime_arn in .deploy/outputs.json; run scripts/deploy.py first", file=sys.stderr)
        return 1

    payload = {"machine": args.machine, "variant": args.variant, "gateway": "live"}
    if args.model:
        payload["model"] = args.model
    # One Runtime session per mission. Session ids must be at least 33 characters.
    session_id = f"mission-{secrets.token_hex(16)}"
    # A live mission can outlast boto3's default 60 s read timeout, and a retried invoke
    # would run the mission, and its actuations, a second time. So: a long timeout, no retries.
    config = Config(read_timeout=900, retries={"total_max_attempts": 1})
    response = r.session().client("bedrock-agentcore", config=config).invoke_agent_runtime(
        agentRuntimeArn=outputs["runtime_arn"], runtimeSessionId=session_id, payload=json.dumps(payload),
        qualifier="DEFAULT",
    )
    result = json.loads(response["response"].read())
    if not result.get("ok"):
        print(json.dumps(result, indent=2))
        return 1

    print(f"session {result['session_id']}\n")
    print_outcome(result)
    if args.save:
        args.save.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"\nfull response written to {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
