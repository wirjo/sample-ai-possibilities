"""Load a ZEOS case, run the kernel to quiescence, and shape the result for
an AgentCore Runtime response: one line per journal event, plus a summary.

This module is deliberately thin. Everything that matters -- scheduling,
preemption, the journal -- is ZEOS (``zeos.driver.Driver`` /
``zeos.core.kernel.Kernel``), imported as a dependency. What's ours is just:
which case to load, which machine answers each decode, and how to render the
result over HTTP.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zeos.core.events import CapabilityChecked, Event, FaultRaised, PipeWritten
from zeos.core.ids import PipeName
from zeos.core.kernel import KernelConfig
from zeos.descriptor.loader import load_case
from zeos.driver import Driver, ScheduledEvent, build_kernel
from zeos.journal.codec import to_line
from zeos.journal.writer import Journal
from zeos.machine.base import MachineBackend
from zeos.monitor.state import render_event

__all__ = [
    "CASES_ROOT",
    "KEY_EVENT_KINDS",
    "Delivery",
    "SeamNotWired",
    "RunResult",
    "resolve_machine",
    "run_case",
    "list_cases",
]

#: Cases ship *with this experiment*, not with ZEOS. ZEOS proper contains no
#: application-specific data (see upstream docs/ProjectDescription/Implementation.md
#: "Demonstration cases are not included in the kernel").
CASES_ROOT = Path(__file__).resolve().parent.parent.parent / "cases"

NS_PER_TICK = Driver.DEFAULT_NS_PER_TICK

logger = logging.getLogger("zeos_agentcore")

#: The journal events that answer "who spoke, what compiled, and which gate
#: answered" -- kept in full (not the ticker's 60-character render) in
#: ``RunResult.key_events``. Named by ``Event.KIND``.
KEY_EVENT_KINDS = frozenset(
    {
        "nli.utterance",
        "nli.compiled",
        "nli.refused",
        "nli.ceiling_applied",
        "nli.echo",
        "nli.authority_narrowed",
        "job.spawned",
        "integrity.demoted",
        "capability.checked",
        "fault.raised",
        "fault.dispatched",
        "pipe.written",
        "world.written",
        "job.completed",
        "job.state",
    }
)


class SeamNotWired(RuntimeError):
    """``machine="bedrock"`` was requested but the Bedrock seat machine isn't
    available yet. See ``zeos_agentcore.machines.bedrock_seam`` for the seam
    this is waiting on, and the README's "what's real vs simulated" section."""


def list_cases() -> list[str]:
    if not CASES_ROOT.is_dir():
        return []
    return sorted(p.name for p in CASES_ROOT.iterdir() if p.is_dir())


def resolve_machine(name: str, *, block_size: int, case: str | None = None) -> MachineBackend | None:
    """``None`` tells ``build_kernel`` to fall back to the case's own
    ``ScriptedMachine`` -- the deterministic, no-model path this deploy proves
    first. ``case`` picks the Bedrock seat's ABI (see ``bedrock_seam.CASE_ABIS``)."""
    normalised = (name or "scripted").strip().lower()
    if normalised == "scripted":
        return None
    if normalised == "bedrock":
        try:
            from zeos_agentcore.machines.bedrock_seam import load_bedrock_machine
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            # Fails loudly, never a silent fallback to the scripted seat.
            raise SeamNotWired(
                f"machine='bedrock' failed to import BedrockClaudeMachine: {exc}. "
                "Is the 'anthropic[bedrock]' dependency installed?"
            ) from exc

        return load_bedrock_machine(block_size=block_size, case=case)
    raise ValueError(f"unknown machine {normalised!r}; expected 'scripted' or 'bedrock'")


@dataclass(frozen=True, slots=True)
class Delivery:
    """Text a device adapter puts on a pipe, ``at_tick`` ticks into the run.

    On a front-door pipe (one declaring ``utterance_source``) the kernel compiles
    it as an utterance from that pipe's principal; on any other pipe it lands as
    tokens. The speaker's identity is the pipe's, never the text's.
    """

    pipe: str
    text: str
    at_tick: int = 0

    @staticmethod
    def from_payload(raw: Any) -> Delivery:
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("pipe"), str)
            or not isinstance(raw.get("text"), str)
        ):
            raise ValueError(f"a delivery needs a string 'pipe' and 'text', got {raw!r}")
        return Delivery(pipe=str(raw["pipe"]), text=str(raw["text"]), at_tick=int(raw.get("at_tick", 0)))

    def scheduled(self) -> ScheduledEvent:
        return ScheduledEvent(at_ns=self.at_tick * NS_PER_TICK, pipe=PipeName(self.pipe), text=self.text)


@dataclass(slots=True)
class RunResult:
    case: str
    machine: str
    ticks: int
    lines: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    deliveries: list[Delivery] = field(default_factory=list)
    #: Full-fidelity journal records (``zeos.journal.codec.encode_record``) for the
    #: ``KEY_EVENT_KINDS`` events, each with its tick.
    key_events: list[dict[str, Any]] = field(default_factory=list)
    #: What the driver drained from each sink pipe, in order: ``{"pipe", "text"}``.
    sinks: list[dict[str, str]] = field(default_factory=list)
    #: The live model's replies, one record per call (``machine="bedrock"`` only).
    model: str | None = None
    system_prompt: str | None = None
    model_replies: list[dict[str, Any]] = field(default_factory=list)
    #: Set when the run stopped early on an exception (e.g. the model refused); the
    #: journal up to that point is still returned.
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "case": self.case,
            "machine": self.machine,
            "ticks": self.ticks,
            "duration_ms": round(self.duration_ms, 3),
            "journal": self.lines,
            "summary": self.summary,
        }
        if self.deliveries:
            out["deliveries"] = [
                {"pipe": d.pipe, "text": d.text, "at_tick": d.at_tick} for d in self.deliveries
            ]
            out["key_events"] = self.key_events
            out["sinks"] = self.sinks
        if self.model is not None:
            out["model"] = self.model
            out["system_prompt"] = self.system_prompt
            out["model_replies"] = self.model_replies
        if self.error is not None:
            out["error"] = self.error
        return out


def run_case(
    case: str,
    *,
    machine: str = "scripted",
    block_size: int = 16,
    max_ticks: int = 64,
    journal_path: Path | None = None,
    deliveries: list[Delivery] | tuple[Delivery, ...] = (),
    backend: MachineBackend | None = None,
) -> RunResult:
    """Run one ZEOS case to quiescence and collect its journal.

    Mirrors what ``zeos run`` / ``demo/counter/run.py`` do on a laptop --
    ``build_kernel`` + ``Driver`` -- the only difference is that the caller is
    an AgentCore Runtime ``/invocations`` handler instead of a CLI.

    ``deliveries`` is the run's external event schedule (e.g. one utterance on
    ``frontdoor.mic``). ``backend`` injects a pre-built machine instead of
    resolving ``machine`` -- the seam the tests use to run the Bedrock seat with
    a fake client.
    """
    case_dir = CASES_ROOT / case
    bundle = load_case(case_dir)

    declared = {str(spec.name) for spec in bundle.pipes}
    for delivery in deliveries:
        if delivery.pipe not in declared:
            raise ValueError(
                f"case {case!r} declares no pipe {delivery.pipe!r}; expected one of {sorted(declared)}"
            )

    if backend is None:
        backend = resolve_machine(machine, block_size=block_size, case=case)

    events: list[Event] = []
    kernel, transport = build_kernel(
        bundle,
        machine=backend,
        journal_sink=events,
        config=KernelConfig(case=bundle.name, max_ticks=max_ticks),
        block_size=block_size,
    )
    journal = Journal(journal_path)
    sinks: list[dict[str, str]] = []
    driver = Driver(
        kernel,
        transport=transport,
        journal=journal,
        on_drain=lambda pipe, tokens: sinks.append(
            {"pipe": str(pipe), "text": " ".join(t.text for t in tokens)}
        ),
    )

    error: str | None = None
    ticks = 0
    start = time.perf_counter()
    try:
        driver.boot(bundle.boot)
        ticks = driver.run(tuple(d.scheduled() for d in deliveries))
    except Exception as exc:
        # A live seat can raise mid-run (a refusal, an exhausted retry, denied
        # credentials); keep the journal it got to, say why it stopped, and log
        # the traceback so CloudWatch has it too. A run with no live seat that
        # raises is a bug, and surfaces as one.
        if not getattr(backend, "replies", None):
            raise
        logger.exception("run of case %s stopped early", case)
        error = f"{type(exc).__name__}: {exc}"
        ticks = kernel.clock.virtual_ns // NS_PER_TICK
    finally:
        journal.close()
    duration_ms = (time.perf_counter() - start) * 1000.0

    lines = [
        f"t{event.clock.virtual_ns // NS_PER_TICK:<4} {render_event(event)}" for event in events
    ]
    key_events = [
        {"tick": event.clock.virtual_ns // NS_PER_TICK, **json.loads(to_line(seq, event))}
        for seq, event in enumerate(events)
        if type(event).KIND in KEY_EVENT_KINDS
    ]
    counts = Counter(type(event).__name__ for event in events)
    summary = {
        "events_total": len(events),
        "events_by_kind": dict(sorted(counts.items())),
        "jobs_booted": len(bundle.boot),
        "boot": [str(name) for name in bundle.boot],
        "refused": len(driver.refused),
        # Which gate answered: every capability check, every fault, and every pipe a
        # job (not a device adapter or the kernel) wrote. ``render_event`` drops
        # falsy fields, so a refused check's ``allowed=False`` is only visible here
        # and in ``key_events``.
        "capability_checks": [
            {
                "job": int(e.job),
                "pipe": str(e.pipe),
                "effective_integrity": int(e.effective_integrity),
                "min_integrity": int(e.min_integrity),
                "allowed": bool(e.allowed),
            }
            for e in events
            if isinstance(e, CapabilityChecked)
        ],
        "faults": [
            {"job": int(e.job), "fault": str(e.fault), "pipe": None if e.pipe is None else str(e.pipe)}
            for e in events
            if isinstance(e, FaultRaised)
        ],
        "job_writes": [
            {"job": int(e.job), "pipe": str(e.pipe), "text": " ".join(e.text)}
            for e in events
            if isinstance(e, PipeWritten) and e.job is not None
        ],
    }
    normalised_machine = (machine or "scripted").strip().lower()
    return RunResult(
        case=case,
        machine=normalised_machine,
        ticks=ticks,
        lines=lines,
        summary=summary,
        duration_ms=duration_ms,
        deliveries=list(deliveries),
        key_events=key_events,
        sinks=sinks,
        model=getattr(backend, "model", None),
        system_prompt=getattr(backend, "system_prompt", None),
        model_replies=list(getattr(backend, "replies", [])),
        error=error,
    )


def stream_case(
    case: str,
    *,
    machine: str = "scripted",
    block_size: int = 16,
    max_ticks: int = 64,
    deliveries: list[Delivery] | tuple[Delivery, ...] = (),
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
    result = run_case(
        case, machine=machine, block_size=block_size, max_ticks=max_ticks, deliveries=deliveries
    )
    for line in result.lines:
        yield "data: " + json.dumps({"line": line}) + "\n\n"
    final: dict[str, Any] = {"summary": result.summary, "ticks": result.ticks, "ok": result.error is None}
    if result.error is not None:
        final["error"] = result.error
    yield "data: " + json.dumps(final) + "\n\n"
