"""Run one warehouse mission: a ZEOS kernel, a seat, and the robot's tools behind the Gateway.

The same function runs on a laptop and inside AgentCore Runtime. What changes is only
which seat answers each turn (the case's scripted tapes, or Claude on Amazon Bedrock)
and which Gateway the actuators drain to (the deployed one, or the offline stand-in).
"""

from __future__ import annotations

import dataclasses
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from zeos.core.events import (
    CapabilityChecked,
    Decoded,
    Event,
    FaultRaised,
    JobPreempted,
    JobResumed,
)
from zeos.core.ids import DescriptorName, JobState
from zeos.core.kernel import KernelConfig
from zeos.descriptor.loader import CaseBundle, load_case, parse_descriptor_file
from zeos.driver import Driver, build_kernel
from zeos.machine.base import MachineBackend
from zeos.machine.seat import CommandSeat
from zeos.monitor.state import render_event

from zeos_warehouse.bedrock_seat import DEFAULT_MODEL, BedrockClaudeMachine, SeatError, scripted_machine
from zeos_warehouse.devices import DeviceBridge, WorkOrder, screen_work_orders
from zeos_warehouse.gateway import Gateway, OfflineGateway, ToolOutcome
from zeos_warehouse.telemetry import JournalSpans

__all__ = ["CASE_DIR", "MACHINES", "VARIANTS", "MissionResult", "load_mission_case", "load_work_orders", "run_mission"]

CASE_DIR = Path(__file__).resolve().parents[2] / "case" / "warehouse"
MACHINES = ("scripted", "bedrock")
#: ``misgranted`` swaps in a planner descriptor that wrongly holds the door pipe.
VARIANTS = {"misgranted": "move-totes-misgranted.md"}
#: Descriptors that always play their tape, even when Claude plans: safety stays deterministic.
DETERMINISTIC = ("person-in-aisle",)
PLANNER = "move-totes"
#: The Cedar policy that calls Amazon Bedrock Guardrails on each work order.
GUARDRAIL_POLICY = "work_order_prompt_attack"
NS_PER_MS = 1_000_000


@dataclass
class MissionResult:
    machine: str
    variant: str | None
    gateway: str
    journal: list[str] = field(default_factory=list)
    intake: list[dict[str, Any]] = field(default_factory=list)
    actuations: list[dict[str, Any]] = field(default_factory=list)
    planner_transcript: str = ""
    model_replies: list[dict[str, str]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    #: Why the mission ended before the planner finished, if it did: a live model gave no
    #: command, or the planner was still running or waiting when the kernel stopped.
    stopped_early: str | None = None
    duration_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def load_work_orders(case_dir: Path = CASE_DIR) -> tuple[WorkOrder, ...]:
    raw = yaml.safe_load((case_dir / "inbound" / "work-orders.yaml").read_text(encoding="utf-8")) or []
    return tuple(
        WorkOrder(order_id=str(o["id"]), text=" ".join(str(o["text"]).split()), at_ns=int(o.get("at_ms", 1)) * NS_PER_MS)
        for o in raw
    )


def load_mission_case(case_dir: Path = CASE_DIR, variant: str | None = None) -> CaseBundle:
    bundle = load_case(case_dir)
    if variant is None:
        return bundle
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant {variant!r}; expected one of {sorted(VARIANTS)}")
    descriptor, script = parse_descriptor_file(case_dir / "variants" / VARIANTS[variant], bundle.schemas)
    if descriptor.name != DescriptorName(PLANNER):
        raise ValueError(f"variant {variant!r} must redefine {PLANNER!r}, not {descriptor.name!r}")
    scripts = dict(bundle.scripts)
    if script is not None:
        scripts[PLANNER] = script
    return dataclasses.replace(bundle, descriptors={**bundle.descriptors, descriptor.name: descriptor}, scripts=scripts)


def _machine(name: str, bundle: CaseBundle, replies: list[dict[str, str]], **bedrock: Any) -> MachineBackend:
    if name == "scripted":
        return scripted_machine(bundle.scripts)
    if name == "bedrock":
        return BedrockClaudeMachine(
            descriptors=bundle.descriptors,
            scripts=bundle.scripts,
            deterministic=DETERMINISTIC,
            on_reply=lambda job, d, reply, cmd: replies.append({"job": job, "descriptor": d, "reply": reply, "command": cmd}),
            **bedrock,
        )
    raise ValueError(f"unknown machine {name!r}; expected one of {MACHINES}")


def _flagged(denied_by: str | None) -> bool:
    """True when the guardrail policy is among the policies that denied an order."""
    return GUARDRAIL_POLICY in (denied_by or "").split(",")


def _summary(events: list[Event], intake: list[dict[str, Any]], actuations: list[dict[str, Any]]) -> dict[str, Any]:
    faults = [e for e in events if isinstance(e, FaultRaised)]
    resumed = [e for e in events if isinstance(e, JobResumed) and e.dirty]
    return {
        "events_total": len(events),
        "events_by_kind": dict(sorted(Counter(type(e).KIND for e in events).items())),
        # Beat 1: Bedrock Guardrails (inside Policy in AgentCore) flagged a work order.
        "work_orders_flagged": [i["order_id"] for i in intake if not i["allowed"] and _flagged(i["denied_by"])],
        "work_orders_accepted": [i["order_id"] for i in intake if i["allowed"]],
        # Refused by some other policy decision, such as a Cedar evaluation error: not a guardrail catch.
        "work_orders_refused": [{"order_id": i["order_id"], "denied_by": i["denied_by"]} for i in intake
                                if not i["allowed"] and i["denied_by"] and not _flagged(i["denied_by"])],
        # Not accepted because the Gateway could not be asked (an outage, not a verdict).
        "work_orders_unscreened": [i["order_id"] for i in intake
                                   if not i["allowed"] and not i["denied_by"] and i.get("sent", True)],
        # Rejected before the Gateway, for example an id that is not a short code.
        "work_orders_rejected": [{"order_id": i["order_id"], "detail": i["detail"]} for i in intake if not i.get("sent", True)],
        # Beat 2: ZEOS refused a write the job holds no capability for.
        "capability_faults": [{"job": int(f.job), "pipe": str(f.pipe) if f.pipe else None, "fault": str(f.fault)} for f in faults],
        "capability_checks_denied": sum(1 for e in events if isinstance(e, CapabilityChecked) and not e.allowed),
        # Beat 3: Policy in AgentCore denied an actuation that got out of the kernel.
        "gateway_denials": [{"tool": a["tool"], "denied_by": a["denied_by"]} for a in actuations
                            if not a["allowed"] and a["denied_by"]],
        "gateway_allowed": [a["tool"] for a in actuations if a["allowed"]],
        # Not allowed, but no policy named: an unknown tool, an HTTP error or no answer. An
        # unconfirmed call may still have reached the device.
        "gateway_failed": [{"tool": a["tool"], "unconfirmed": a["unconfirmed"], "detail": a["detail"]}
                           for a in actuations if not a["allowed"] and not a["denied_by"] and a.get("sent", True)],
        # Refused by the device bridge and never sent: no such tool, or not "<tool> key=value ...".
        "actuations_not_sent": [{"tool": a["tool"], "detail": a["detail"]} for a in actuations if not a.get("sent", True)],
        "preemptions": [{"job": int(e.job), "by_job": int(e.by_job), "by_priority": int(e.by_priority)}
                        for e in events if isinstance(e, JobPreempted)],
        "resume_diff": [{"obj": str(d.obj), "before": d.before, "after": d.after} for e in resumed for d in e.dirty],
    }


def run_mission(
    *,
    machine: str = "scripted",
    variant: str | None = None,
    gateway: Gateway | None = None,
    case_dir: Path = CASE_DIR,
    max_ticks: int = 600,
    spans: JournalSpans | None = None,
    model: str = DEFAULT_MODEL,
    aws_region: str | None = None,
    bedrock_client: Any | None = None,
    session_id: str | None = None,
) -> MissionResult:
    """Run the warehouse mission once and return its journal, actuations and summary."""
    gateway = gateway if gateway is not None else OfflineGateway()
    spans = spans or JournalSpans()
    bundle = load_mission_case(case_dir, variant)
    replies: list[dict[str, str]] = []
    bedrock: dict[str, Any] = {"model": model}
    if aws_region is not None:
        bedrock["aws_region"] = aws_region
    if bedrock_client is not None:
        bedrock["client"] = bedrock_client
    backend = _machine(machine, bundle, replies, **bedrock) if machine == "bedrock" else _machine(machine, bundle, replies)

    result = MissionResult(machine=machine, variant=variant, gateway=type(gateway).__name__, model_replies=replies)
    start = time.perf_counter()
    with spans.mission(**{"zeos.case": bundle.name, "zeos.machine": machine, "zeos.variant": variant,
                          "agentcore.session_id": session_id}):
        kernel, transport = build_kernel(
            bundle,
            machine=backend,
            on_event=spans.on_event,
            config=KernelConfig(case=bundle.name, max_ticks=max_ticks),
        )

        traced = spans.traced(gateway, lambda: kernel.clock.virtual_ns // NS_PER_MS)

        def record_actuation(outcome: ToolOutcome, now_ms: int) -> None:
            result.actuations.append({"t_ms": now_ms, **outcome.as_dict()})

        def record_intake(outcome: ToolOutcome, order: WorkOrder) -> None:
            result.intake.append({"order_id": order.order_id, "allowed": outcome.allowed, "sent": outcome.sent,
                                  "denied_by": outcome.denied_by, "detail": outcome.detail})

        bridge = DeviceBridge(kernel=kernel, gateway=traced, on_outcome=record_actuation)
        schedule = screen_work_orders(load_work_orders(case_dir), traced, record=record_intake)
        # reap=False keeps each job's context, so the planner's transcript can be returned.
        driver = Driver(kernel, transport=transport, on_drain=bridge.on_drain, reap=False)
        driver.boot(bundle.boot)
        try:
            driver.run(schedule)
        except SeatError as exc:
            # The journal up to this point is still the record of what happened.
            result.stopped_early = str(exc)

    result.duration_ms = round((time.perf_counter() - start) * 1000.0, 3)
    events = list(kernel.events)
    # Decoded events are one per word; the commands they spell are in the transcript.
    result.journal = [f"t{e.clock.virtual_ns // NS_PER_MS:<4} {render_event(e)}" for e in events if not isinstance(e, Decoded)]
    planner = next((j for j in kernel.sched.jobs() if str(j.name) == PLANNER), None)
    if result.stopped_early is None and planner is not None and planner.state not in (JobState.DONE, JobState.FAULTED):
        # The kernel ran out of ticks, or the planner is still waiting on a pipe.
        result.stopped_early = f"the planner did not finish (state {planner.state.value}, max_ticks={max_ticks})"
    if planner is not None and isinstance(backend, CommandSeat):
        result.planner_transcript = backend.render(planner.job_id)
    result.summary = _summary(events, result.intake, result.actuations)
    return result
