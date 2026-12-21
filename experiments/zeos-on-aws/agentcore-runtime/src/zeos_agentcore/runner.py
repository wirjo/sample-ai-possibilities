"""Load a ZEOS case, run the kernel to quiescence, and shape the result for
an AgentCore Runtime response: one line per journal event, plus a summary.

This module is deliberately thin. Everything that matters -- scheduling,
preemption, the journal -- is ZEOS (``zeos.driver.Driver`` /
``zeos.core.kernel.Kernel``), imported as a dependency. What's ours is just:
which case to load, which machine answers each decode, and how to render the
result over HTTP.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zeos.core.events import Event
from zeos.core.kernel import KernelConfig
from zeos.descriptor.loader import load_case
from zeos.driver import Driver, build_kernel
from zeos.journal.writer import Journal
from zeos.machine.base import MachineBackend
from zeos.monitor.state import render_event

__all__ = ["CASES_ROOT", "SeamNotWired", "RunResult", "resolve_machine", "run_case", "list_cases"]

#: Cases ship *with this experiment*, not with ZEOS. ZEOS proper contains no
#: application-specific data (see upstream docs/ProjectDescription/Implementation.md
#: "Demonstration cases are not included in the kernel").
CASES_ROOT = Path(__file__).resolve().parent.parent.parent / "cases"

NS_PER_TICK = Driver.DEFAULT_NS_PER_TICK


class SeamNotWired(RuntimeError):
    """``machine="bedrock"`` was requested but the Bedrock seat machine isn't
    available yet. See ``zeos_agentcore.machines.bedrock_seam`` for the seam
    this is waiting on, and the README's "what's real vs simulated" section."""


def list_cases() -> list[str]:
    if not CASES_ROOT.is_dir():
        return []
    return sorted(p.name for p in CASES_ROOT.iterdir() if p.is_dir())


def resolve_machine(name: str, *, block_size: int) -> MachineBackend | None:
    """``None`` tells ``build_kernel`` to fall back to the case's own
    ``ScriptedMachine`` -- the deterministic, no-model path this deploy proves
    first."""
    normalised = (name or "scripted").strip().lower()
    if normalised == "scripted":
        return None
    if normalised == "bedrock":
        from zeos_agentcore.machines.bedrock_seam import load_bedrock_machine

        return load_bedrock_machine(block_size=block_size)
    raise ValueError(f"unknown machine {normalised!r}; expected 'scripted' or 'bedrock'")


@dataclass(slots=True)
class RunResult:
    case: str
    machine: str
    ticks: int
    lines: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "case": self.case,
            "machine": self.machine,
            "ticks": self.ticks,
            "duration_ms": round(self.duration_ms, 3),
            "journal": self.lines,
            "summary": self.summary,
        }


def run_case(
    case: str,
    *,
    machine: str = "scripted",
    block_size: int = 16,
    max_ticks: int = 64,
    journal_path: Path | None = None,
) -> RunResult:
    """Run one ZEOS case to quiescence and collect its journal.

    Mirrors what ``zeos run`` / ``demo/counter/run.py`` do on a laptop --
    ``build_kernel`` + ``Driver`` -- the only difference is that the caller is
    an AgentCore Runtime ``/invocations`` handler instead of a CLI.
    """
    case_dir = CASES_ROOT / case
    bundle = load_case(case_dir)

    backend = resolve_machine(machine, block_size=block_size)

    events: list[Event] = []
    kernel, transport = build_kernel(
        bundle,
        machine=backend,
        journal_sink=events,
        config=KernelConfig(case=bundle.name, max_ticks=max_ticks),
        block_size=block_size,
    )
    journal = Journal(journal_path)
    driver = Driver(kernel, transport=transport, journal=journal)

    start = time.perf_counter()
    driver.boot(bundle.boot)
    ticks = driver.run(())
    journal.close()
    duration_ms = (time.perf_counter() - start) * 1000.0

    lines = [
        f"t{event.clock.virtual_ns // NS_PER_TICK:<4} {render_event(event)}" for event in events
    ]
    counts = Counter(type(event).__name__ for event in events)
    summary = {
        "events_total": len(events),
        "events_by_kind": dict(sorted(counts.items())),
        "jobs_booted": len(bundle.boot),
        "boot": [str(name) for name in bundle.boot],
        "refused": len(driver.refused),
    }
    normalised_machine = (machine or "scripted").strip().lower()
    return RunResult(
        case=case,
        machine=normalised_machine,
        ticks=ticks,
        lines=lines,
        summary=summary,
        duration_ms=duration_ms,
    )


def stream_case(
    case: str,
    *,
    machine: str = "scripted",
    block_size: int = 16,
    max_ticks: int = 64,
) -> Iterator[str]:
    """Same run, shaped as SSE lines for AgentCore Runtime's streaming response.

    The kernel run itself is not re-architected to yield mid-flight (a
    scripted run to quiescence finishes in well under a second, so there is
    nothing to overlap with network time); what streams is the journal
    *delivery*, one ``data:`` frame per event, immediately followed by a final
    frame carrying the summary. See the README's "what's real vs simulated"
    section -- this is honestly described as streamed delivery of a completed
    run, not token-by-token live streaming of the kernel itself.
    """
    import json

    result = run_case(case, machine=machine, block_size=block_size, max_ticks=max_ticks)
    for line in result.lines:
        yield "data: " + json.dumps({"line": line}) + "\n\n"
    yield "data: " + json.dumps({"summary": result.summary, "ticks": result.ticks}) + "\n\n"
