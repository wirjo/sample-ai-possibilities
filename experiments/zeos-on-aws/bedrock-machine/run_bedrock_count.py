#!/usr/bin/env python3
"""Run the ``bedrock_count`` case: two jobs, each tallying to three and handing
off to a fresh instance of themselves, on either a scripted tape or live
Amazon Bedrock Claude.

    uv run python run_bedrock_count.py                       # scripted, no AWS
    uv run python run_bedrock_count.py --machine bedrock      # live Bedrock
    uv run python run_bedrock_count.py --machine bedrock \\
        --model us.anthropic.claude-sonnet-5 --aws-region us-east-1

Wires the kernel up the same way ZEOS's own demo scripts do (see
``Implementation.md`` §3 and ``demo/counter/run.py`` upstream for the pattern
this follows) -- this file is new code against the public ``zeos.core`` /
``zeos.machine`` / ``zeos.descriptor`` / ``zeos.journal`` / ``zeos.monitor`` /
``zeos.world`` API, not a copy of any demo script, and the case it loads
(``cases/bedrock_count/``) is original to this repository, not ZEOS's own
``simple_count``.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from zeos.core.events import Decoded, Event
from zeos.core.ids import ObjectName
from zeos.core.kernel import Kernel, KernelConfig
from zeos.core.pipes import PipeTable
from zeos.core.resources import ResourceTable
from zeos.core.vectors import VectorTable
from zeos.descriptor.loader import load_case
from zeos.journal.writer import Journal
from zeos.machine.base import MachineBackend
from zeos.machine.seat import CommandSeat, TapeSource
from zeos.monitor.state import render_event
from zeos.world.store import WorldStore

from zeos_bedrock_machine import COUNT_ABI, DEFAULT_MODEL, BedrockClaudeMachine

HERE = Path(__file__).resolve().parent
DEFAULT_CASE = HERE / "cases" / "bedrock_count"

#: Virtual wall-clock cost of one token boundary; the kernel never sees real
#: seconds, and a live Bedrock call's real latency never reaches it either.
NS_PER_TICK = 1_000_000


def build_machine(args: argparse.Namespace, bundle) -> MachineBackend:
    if args.machine == "bedrock":
        kwargs: dict[str, object] = {}
        if args.model is not None:
            kwargs["model"] = args.model
        if args.aws_region is not None:
            kwargs["aws_region"] = args.aws_region
        if args.effort is not None:
            kwargs["effort"] = args.effort
        return BedrockClaudeMachine(abi=COUNT_ABI, **kwargs)
    # Scripted: the same case's "script:" steps, played by the generic
    # CommandSeat/TapeSource pair rather than ScriptedMachine, so the exact
    # command-parsing path a live seat uses is exercised with no model and no
    # network. See zeos.machine.seat for the contract.
    return CommandSeat(source=TapeSource(bundle.scripts), abi=COUNT_ABI)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks", type=int, default=80, help="token boundaries to run")
    parser.add_argument(
        "--machine",
        choices=("scripted", "bedrock"),
        default="scripted",
        help="what answers each turn: this case's own scripted tape, or live "
        "Amazon Bedrock Claude (needs AWS credentials; see README)",
    )
    parser.add_argument("--journal", default=None, help="also write the journal here (JSONL)")
    parser.add_argument("--case", default=str(DEFAULT_CASE), help="case directory to load")
    parser.add_argument(
        "--model", default=None, help=f"Bedrock inference profile id (default: {DEFAULT_MODEL})"
    )
    parser.add_argument("--aws-region", default=None, help="region for AnthropicBedrock")
    parser.add_argument("--effort", default=None, choices=("low", "medium", "high"))
    args = parser.parse_args(argv)

    bundle = load_case(Path(args.case))
    machine = build_machine(args, bundle)

    events: list[Event] = []
    world = WorldStore()
    kernel = Kernel(
        descriptors=bundle.descriptors,
        machine=machine,
        pipes=PipeTable(bundle.pipes),
        vectors=VectorTable(bundle.vectors),
        world=world,
        resources=ResourceTable(bundle.resources),
        platforms=bundle.platforms,
        principals=bundle.principals,
        gates=bundle.gates,
        journal_sink=events,
        config=KernelConfig(case=bundle.name, max_ticks=args.ticks),
    )
    for obj, value in sorted(bundle.world.items()):
        world.set(ObjectName(obj), value, at=kernel.clock)

    kernel.start()
    for name in bundle.boot:
        kernel.spawn(name)

    journal = Journal(Path(args.journal)) if args.journal else None
    seen = 0
    tick = 0
    for tick in range(args.ticks):
        kernel.advance_time(tick * NS_PER_TICK)
        runnable = kernel.tick()
        for event in events[seen:]:
            print(f"  t{tick:<4} {render_event(event)}")
            if isinstance(event, Decoded):
                print(f'  t{tick:<4}   decoded "{" ".join(event.text)}"')
        if journal is not None:
            journal.extend(events[seen:])
        seen = len(events)
        if not runnable:
            print(f"  t{tick:<4} nothing runnable")
            break

    print(f"\n{len(events)} journal events over {tick + 1} boundaries")
    if journal is not None:
        journal.close()
        print(f"journal written to {args.journal}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
