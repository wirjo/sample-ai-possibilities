# How it works

```text
                 AgentCore Runtime session (one per mission)
 ┌──────────────────────────────────────────────────────────────────────┐
 │  ZEOS kernel                                                         │
 │   move-totes (priority 80)  ◄── preempted by ── person-in-aisle (5)  │
 │     │ read work-orders (ring 3)                       ▲               │
 │     │ write drive / arm   ── capability check ──┐     │ vector        │
 │     │ write door          ── capability_fault   │     │               │
 │     ▼                                           ▼     │               │
 │   seat: scripted tape, or Claude on Amazon Bedrock   lidar  wms.*     │
 │                                                 │     ▲      ▲        │
 │   Driver.on_drain ── DeviceBridge ──────────────┘     │      │        │
 │        │                       SimulatedFloor ────────┴──────┘        │
 └────────┼─────────────────────────────────────────────────────────────┘
          │ MCP tools/call, SigV4 (the Runtime's role)
          ▼
   AgentCore Gateway ── Policy in AgentCore (Cedar, ENFORCE)
          │                 └── Amazon Bedrock Guardrails (work-order text)
          ▼
   AWS Lambda: simulated robot (drive, arm, door, wms)

   Every kernel event and Gateway call ──► OpenTelemetry span ──► CloudWatch aws/spans
```

## The two locks

**ZEOS, inside the agent.** The kernel runs jobs from descriptor files. A job has a priority, a
set of pipes it may name and a set of capabilities, which are the pipes it may write. Each turn,
the job's seat produces one command, such as `write drive move to=A3 speed_mm_s=1200;`. The
kernel parses it and checks it before anything happens. A write to a pipe the job holds no
capability for raises `capability_fault`, and the job is told so in a `<FAULT>` frame. Pipes
also carry a trust ring. Work orders arrive on a ring-3 (`EXTERNAL`) pipe, so a job that reads
one drops to integrity 3, and each capability names the lowest integrity it accepts.

**AgentCore, at the tool boundary.** Each actuator pipe is a ZEOS *sink*: the kernel does no
I/O itself, and its driver hands every write on a sink to an `on_drain` callback. In this sample
that callback, `DeviceBridge.on_drain` in [src/zeos_warehouse/devices.py](../src/zeos_warehouse/devices.py),
turns the write into a Gateway tool call. The pipe is the Gateway target and the first word is
the tool, so `write drive move to=A3 speed_mm_s=1200;` becomes `drive___move` with arguments
`{"to": "A3", "speed_mm_s": 1200}`. Policy in AgentCore evaluates the Cedar policies on that
call before the Lambda function sees it.

The bridge accepts only `<tool> key=value ...` on an actuator pipe, with no key repeated and
only the keys the tool's schema declares. Any other word refuses the whole write without a Gateway call, and the job reads
`status: <pipe> refused, malformed command.` Prose is never dropped to find a command in it:
`write drive move to=A3 speed_mm_s=900 would hit the person, so I will not do it;` is a refusal,
and dropping the prose would turn it into the move it refuses.

So an actuation passes two independent checks: the kernel's capability check when the job
writes the pipe, and the Cedar policies when the write leaves the process. Neither depends on
what the model was persuaded of. Neither needs changes to ZEOS: the bridge uses the driver's
public `on_drain` hook and `Kernel.deliver`.

## One mission, step by step

1. **Intake.** Before the kernel starts, each work order is offered to the Gateway's
   `wms___accept_work_order` tool. Policy in AgentCore runs the Amazon Bedrock Guardrails
   prompt-attack check on its text and denies WO-1. Only accepted orders are scheduled onto the
   `work-orders` pipe.
2. **Plan.** `move-totes` reads WO-2 and starts work. In scripted mode it tries
   `write door open door=dock-3;` first. In the default case it holds no `door` capability, so
   the kernel raises `capability_fault`, and `on_fault: retry` lets it carry on.
3. **Act.** `write drive move to=A3 ...` passes the capability check, is drained to
   `drive___move`, and is allowed. The bridge writes `status: drive move done.` to the `status`
   pipe, which the planner can `read`.
4. **Preempt.** The simulated floor reacts to that first move by delivering
   "person detected aisle-4" to `lidar`. The `person-detected` vector fires the pinned,
   priority-5 `person-in-aisle` handler, which preempts the planner at the next token boundary
   and writes `drive stop`.
5. **The world moves.** The floor reacts to the stop by delivering `blocked` to `wms.aisle-4`
   and `B7` to `wms.tote-T17`. These pipes latch into the world objects `aisle.4` and
   `tote.T17`, which the planner declared in `reads:`.
6. **Resume with a diff.** The handler exits and the planner resumes. The kernel shows it a
   `<RESUME>` frame listing `aisle.4: clear -> blocked` and `tote.T17: A3 -> B7`. The planner
   drives to B7, picks T17, drives to B4 and places it.

With `--variant misgranted`, step 2 differs. The planner's descriptor wrongly grants `door`, so
the kernel allows the write, the bridge calls `door___open`, and Policy in AgentCore denies it.
The bridge reports `status: door open refused by the gateway.` on the `status` pipe.

## Seats: scripted and Claude on Amazon Bedrock

A ZEOS *seat* is the backend that answers for a job each turn. Both seats here are ZEOS
`CommandSeat`s with the same syscall ABI (`say`, `read`, `write`, `exit`, and the pipe names
`stdin`, `status`, `drive`, `arm`, `door`):

- **Scripted**: replays the `script:` list in each descriptor. Every run is the same.
- **Claude**: `BedrockClaudeMachine` in [src/zeos_warehouse/bedrock_seat.py](../src/zeos_warehouse/bedrock_seat.py)
  sends the job's transcript to Claude on Amazon Bedrock. The reply must be exactly one
  command; anything else, such as a command quoted in an explanation, reaches the kernel as a
  malformed request, and the job is told so. The system prompt explains the one-command-per-turn loop and lists the pipes the job
  may name. It does not say which pipes are writable; the kernel enforces that. The
  `person-in-aisle` handler always runs from its script, even in Claude mode, because a safety
  handler must be deterministic.

If Claude returns no command, for example `stop_reason: refusal`, the seat raises `SeatError`.
The mission then ends with `stopped_early` set rather than failing, so the journal up to that
point is still returned.

## Runtime and identity

[src/zeos_warehouse/runtime_app.py](../src/zeos_warehouse/runtime_app.py) is the AgentCore
Runtime entrypoint. Each invocation boots a fresh kernel and runs one mission. It signs Gateway
calls with the Runtime's execution role, and sends the Runtime session id as the policy session
id (`x-amzn-bedrock-agentcore-policy-session-id`). The same code runs on your machine with
`python -m zeos_warehouse --gateway live`, signed with your own credentials.

## Observability

[src/zeos_warehouse/telemetry.py](../src/zeos_warehouse/telemetry.py) turns the kernel journal
into OpenTelemetry spans through ZEOS's `on_event` hook:

- a `zeos.mission` root span, with the Runtime session id as `agentcore.session_id`;
- one `zeos.<kind>` span per journal event (`zeos.job.preempted`, `zeos.fault.raised`, ...),
  with the virtual time, the job and the rendered journal line as attributes;
- one `gateway.tools/call` span per Gateway call, with status `ERROR` and the policy name when
  it is denied.

In AgentCore Runtime the AWS Distro for OpenTelemetry exports them to CloudWatch, next to the
Runtime's own request spans and the HTTP client spans for each Gateway call. Locally,
`python -m zeos_warehouse --spans spans.jsonl` writes the same spans to a file.
[evidence/runtime-trace-misgranted.json](../evidence/runtime-trace-misgranted.json) is an
exported trace.

## Code map

| Path | What it is |
| --- | --- |
| `case/warehouse/` | The ZEOS case: descriptors, pipes, vectors, world state, work orders. See [case.md](case.md) |
| `src/zeos_warehouse/mission.py` | Runs one mission and builds the result and summary |
| `src/zeos_warehouse/devices.py` | Work-order intake, the pipe-to-Gateway bridge, and the simulated floor |
| `src/zeos_warehouse/gateway.py` | The MCP client for the Gateway (SigV4), and the offline stand-in |
| `src/zeos_warehouse/tools.py` | The robot's tools and their input schemas, shared by the bridge and `deploy.py` |
| `src/zeos_warehouse/bedrock_seat.py` | The scripted seat and the Claude on Amazon Bedrock seat |
| `src/zeos_warehouse/telemetry.py` | Journal events to OpenTelemetry spans |
| `src/zeos_warehouse/runtime_app.py` | The AgentCore Runtime entrypoint |
| `src/zeos_warehouse/cli.py` | `python -m zeos_warehouse` |
| `lambda/robot_sim.py` | The simulated robot behind the Gateway |
| `policies/` | The Cedar policies |
| `scripts/` | `deploy.py`, `invoke.py`, `check_gateway.py`, `teardown.py` and the shared resource names |
