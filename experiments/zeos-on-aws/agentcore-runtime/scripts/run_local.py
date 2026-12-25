#!/usr/bin/env python3
"""Run a case in-process -- the same ``invoke()`` AgentCore Runtime calls -- and
save the full response as evidence.

The local half of the ``front_door`` runs: same payload, same code path as
``scripts/invoke.py`` sends to the deployed runtime, minus the network.
``--machine bedrock`` calls live Claude on Amazon Bedrock with the ambient AWS
credentials (``AWS_PROFILE`` / ``AWS_REGION``).

Usage (from experiments/zeos-on-aws/agentcore-runtime):
    PYTHONPATH=src .venv/bin/python scripts/run_local.py --case front_door \\
        --machine bedrock --deliver frontdoor.mic "bring me the window glass" \\
        --save evidence/front_door_visitor_local.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zeos_agentcore.main import invoke  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="edge_patrol")
    parser.add_argument("--machine", default="scripted", choices=("scripted", "bedrock"))
    parser.add_argument("--max-ticks", type=int, default=64)
    parser.add_argument(
        "--deliver",
        nargs=2,
        action="append",
        metavar=("PIPE", "TEXT"),
        default=[],
        help="put TEXT on PIPE at tick 0 (repeatable)",
    )
    parser.add_argument("--save", default=None, help="write the full response here as JSON")
    args = parser.parse_args()

    payload = {
        "case": args.case,
        "machine": args.machine,
        "max_ticks": args.max_ticks,
        "deliveries": [{"pipe": pipe, "text": text} for pipe, text in args.deliver],
    }
    start = time.perf_counter()
    response = invoke(payload)
    wall_clock_ms = (time.perf_counter() - start) * 1000.0

    evidence = {
        "where": "local",
        "aws_region": os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
        "payload": payload,
        "wall_clock_ms": round(wall_clock_ms, 1),
        "response": response,
    }
    print(json.dumps(evidence, indent=2)[:4000])
    print(f"\nwall_clock_ms={evidence['wall_clock_ms']} ok={response.get('ok')}")

    if args.save:
        out_path = Path(args.save)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n")
        print(f"[saved] {out_path}")
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
