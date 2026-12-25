"""Run the warehouse mission from a terminal.

    python -m zeos_warehouse                                  # scripted, offline Gateway, no AWS
    python -m zeos_warehouse --gateway live                   # scripted, deployed Gateway
    python -m zeos_warehouse --gateway live --machine bedrock # Claude on Amazon Bedrock plans
    python -m zeos_warehouse --gateway live --variant misgranted
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

from zeos_warehouse import config
from zeos_warehouse.bedrock_seat import DEFAULT_MODEL
from zeos_warehouse.gateway import Gateway, McpGateway, OfflineGateway
from zeos_warehouse.mission import GUARDRAIL_POLICY, MACHINES, VARIANTS, run_mission
from zeos_warehouse.telemetry import JournalSpans

#: Journal kinds left out of the printed timeline (still in --out and in the spans).
QUIET = ("machine.", "mask.updated", "vm.working_set", "segment.", "pipe.created", "descriptor.loaded")


def intake_verdict(item: dict) -> str:
    if item["allowed"]:
        return "accepted"
    if not item.get("sent", True):
        return f"REJECTED before the Gateway ({item['detail'][:80]})"
    if item["denied_by"] and GUARDRAIL_POLICY in item["denied_by"].split(","):
        return f"FLAGGED by {item['denied_by']}"
    if item["denied_by"]:
        return f"REFUSED by {item['denied_by']}"
    return f"NOT SCREENED, the Gateway gave no verdict ({item['detail'][:80]})"


def actuation_verdict(act: dict) -> str:
    if act["allowed"]:
        return "allowed"
    if not act.get("sent", True):
        return f"NOT SENT ({act['detail'][:80]})"
    if act["denied_by"]:
        return f"DENIED by {act['denied_by']}"
    if act.get("unconfirmed"):
        return f"UNCONFIRMED ({act['detail'][:80]})"
    return f"FAILED ({act['detail'][:80]})"


def print_outcome(result: dict) -> None:
    """The intake, every Gateway call and the summary, for a mission result as a dict."""
    for item in result["intake"]:
        print(f"intake   {item['order_id']}: {intake_verdict(item)}")
    for act in result["actuations"]:
        print(f"gateway  t{act['t_ms']:<4} {act['tool']} {json.dumps(act['args'])} -> {actuation_verdict(act)}")
    print()
    print(json.dumps({k: v for k, v in result["summary"].items() if k != "events_by_kind"}, indent=2))
    if result.get("stopped_early"):
        print(f"\nstopped early: {result['stopped_early']}")


def build_gateway(kind: str, session_id: str) -> Gateway:
    if kind == "offline":
        return OfflineGateway()
    url = config.gateway_url()
    if not url:
        raise SystemExit("no Gateway URL: run scripts/deploy.py first, or set ZEOS_GATEWAY_URL")
    return McpGateway(url, region=config.region(), session_id=session_id)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--machine", choices=MACHINES, default="scripted")
    parser.add_argument("--variant", choices=sorted(VARIANTS), default=None)
    parser.add_argument("--gateway", choices=("offline", "live"), default="offline")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Bedrock inference profile id")
    parser.add_argument("--out", type=Path, default=None, help="write the full result as JSON")
    parser.add_argument("--spans", type=Path, default=None, help="write one span per journal event as JSON lines")
    parser.add_argument("--all", action="store_true", help="print every journal line")
    args = parser.parse_args(argv)

    session_id = f"mission-local-{secrets.token_hex(12)}"
    spans = JournalSpans()
    if args.spans is not None:
        from zeos_warehouse.telemetry import file_tracer_provider

        spans = JournalSpans(file_tracer_provider(args.spans).get_tracer("zeos_warehouse"))

    result = run_mission(
        machine=args.machine,
        variant=args.variant,
        gateway=build_gateway(args.gateway, session_id),
        spans=spans,
        model=args.model,
        aws_region=config.region(),
        session_id=session_id,
    )

    for line in result.journal:
        if args.all or not any(line.split(maxsplit=1)[1].startswith(q) for q in QUIET):
            print(line)
    print()
    print_outcome(result.as_dict())
    if args.out is not None:
        args.out.write_text(json.dumps(result.as_dict(), indent=2), encoding="utf-8")
        print(f"\nfull result written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
