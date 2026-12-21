# ZEOS on Amazon Bedrock AgentCore Runtime

Packages [ZEOS](https://github.com/metacognitionai/zeos) -- "a transformer
operating system" -- as an agent that runs inside **Amazon Bedrock AgentCore
Runtime**. Built to prove one line in an AWS x Metacognition explainer video:

> **AgentCore runs the agent. ZEOS runs what's inside it.**

AgentCore Runtime hosts the process: one managed session per invocation,
scaling, identity, and observability. Everything that process does once
invoked is drive a ZEOS kernel -- schedule jobs, preempt, journal every
event -- exactly as it would on a laptop. This repo contains no ZEOS kernel
code; ZEOS is a pinned dependency (see [Licensing](#licensing)).

## Architecture

```
 robot / edge device
        |  (future: sends a case + events over the network)
        v
 Amazon Bedrock AgentCore Runtime            <- this experiment deploys this
   session = one microVM, one invocation
   entrypoint: src/zeos_agentcore/main.py
        |
        v
 ZEOS kernel (zeos.core / zeos.driver)        <- pip dependency, pinned commit
   schedules jobs, journals every event
        |
        v
 model seat (zeos.machine.base.MachineBackend)
   machine="scripted"  -> ScriptedMachine: deterministic tape, no model, proves
                           the deploy independently of any model seat
   machine="bedrock"   -> BedrockClaudeMachine: live Claude on Amazon Bedrock,
                           called through AnthropicBedrock, via the kernel's
                           CommandSeat (say/spawn/exit syscalls)
                           (next: vLLM on EC2, for full protected-mode runs)
```

`POST /invocations` loads a case (a small tree of descriptor files under
`cases/`), runs the kernel to completion (or `max_ticks`), and returns the
journal -- one line per event, the same text `zeos run` or
`demo/counter/run.py` prints on a laptop -- plus a summary. `stream: true`
gets the same thing back as Server-Sent Events, one frame per event.

## What's real vs. simulated

| Claim | Status |
| --- | --- |
| AgentCore Runtime actually hosts this agent (container, `/invocations`, `/ping`, CloudWatch logs) | **Real** -- see `evidence/` |
| `machine="scripted"`: the ZEOS kernel schedules, preempts, and journals two jobs, deterministically, inside that runtime | **Real** -- byte-for-byte same journal locally and remotely (`evidence/local_invoke_trimmed.json` vs. `evidence/invoke_output.json`) |
| `machine="bedrock"`: a live Claude-on-Bedrock call answers each token boundary, through AgentCore Runtime | **Real, live-proven.** `BedrockClaudeMachine` (vendored from the `bedrock-machine` sibling experiment, which landed while this was being built) is wired in. `evidence/invoke_bedrock_output.json` is a real `invoke_agent_runtime` call against the deployed ARN below: real Claude-on-Bedrock text (`"Reading 1: all clear;"`, ...), ~9.8s latency (consistent with real network calls, not the scripted path's ~1ms), and -- genuinely useful evidence -- the kernel's own capability check catching the live model's mistake: it tried `spawn patrol;` (a name that isn't `sentry`'s declared child) and the kernel raised and escalated a `capability_fault` rather than letting it through. Unit-proven offline with a fake client too, in `tests/test_bedrock_seam.py`. |
| Streaming (`stream: true`) | **Real** SSE delivery of a completed run's journal, one frame per event -- **not** token-by-token live streaming of the kernel mid-flight. A scripted run finishes in milliseconds, so there is nothing to overlap with network time; this is honestly "stream the result," not "watch it think." |
| Journal events as CloudWatch log lines | **Real**, at the basic `logger.info()` level -- see `evidence/cloudwatch_sample.log`. Structured OTEL spans per journal event (not just text logs) are a next step, below. |
| Attention mass, protected-mode policy conclusions | **Not attempted here** -- inherited from ZEOS itself: the scripted machine's attention is synthetic, and Bedrock's Claude API gives tokens and a stop reason, not KV-block masks (see upstream `docs/ProjectDescription/Implementation.md` and the bedrock-machine sibling's README). Nothing in this experiment's journal supports a protected-mode claim. |
| AgentCore Policy / Gateway as an outer deterministic lock | **Not implemented** -- see Next steps. |

## The case: `edge_patrol`

Two original descriptor files under `cases/edge_patrol/goals/`: `sentry`
(reports five sensor readings, then hands off to a fresh instance of itself)
and `courier` (relays five status packets, same pattern). Same *shape* as
ZEOS's own `demo/counter/simple_count` (two equal-priority jobs so the
scheduler has a tie to break every turn) but authored fresh for this
experiment's robot/edge framing -- not copied from upstream. ZEOS's own docs
are explicit that cases are not part of the kernel and live with whatever
needs them (`docs/ProjectDescription/Implementation.md`), so writing an
original one here is the intended way to use it, not a workaround.

## Repository layout

```
src/zeos_agentcore/
  main.py                        AgentCore entrypoint (BedrockAgentCoreApp + @app.entrypoint)
  runner.py                      load a case, run the kernel, shape journal+summary
  machines/
    bedrock_seam.py              machine="bedrock" -> BedrockClaudeMachine (or a clean SeamNotWired)
    bedrock_claude_machine.py    vendored from the bedrock-machine sibling experiment (MIT-0, same repo)
cases/edge_patrol/                the case this deploy ships and proves
Dockerfile                        ARM64 container image for AgentCore Runtime
requirements.txt / pyproject.toml ZEOS pinned as a git dependency (see Licensing)
scripts/
  deploy.py                      ECR repo, IAM execution role, build+push, create/update agent runtime
  invoke.py                      invoke the deployed runtime, save (trimmed) evidence
  teardown.py                    delete everything deploy.py created
tests/                            pytest -- run before every deploy
evidence/                         real local + remote run outputs, trimmed
```

## Running it

Local, before deploying (no AWS needed for `machine="scripted"`):

```bash
cd experiments/zeos-on-aws/agentcore-runtime
uv venv .venv && uv pip install -p .venv -r requirements.txt
PYTHONPATH=src .venv/bin/python -m pytest tests/ -v

# Exactly the AgentCore contract: POST /invocations, GET /ping
PYTHONPATH=src .venv/bin/python -m uvicorn zeos_agentcore.main:app --port 8080 &
curl -s http://localhost:8080/ping
curl -s -X POST http://localhost:8080/invocations \
  -H 'Content-Type: application/json' \
  -d '{"case":"edge_patrol","machine":"scripted","max_ticks":32}'
```

Deploy, invoke, tear down (needs AWS profile `default` or `wirjo-edge` with
AgentCore Runtime + ECR + IAM permissions; region `us-east-1` by default --
override with `AWS_REGION`):

```bash
AWS_PROFILE=default python3 scripts/deploy.py
AWS_PROFILE=default python3 scripts/invoke.py --case edge_patrol --machine scripted --save evidence/invoke_output.json
AWS_PROFILE=default python3 scripts/invoke.py --machine bedrock     # live Claude on Bedrock, once wired
AWS_PROFILE=default python3 scripts/teardown.py                      # delete everything deploy.py created
```

## Deployed

- **Region:** us-east-1
- **agentRuntimeArn:** `arn:aws:bedrock-agentcore:us-east-1:575108946562:runtime/zeos_agentcore_demo-ba1SgW8Ys0` (also in `evidence/deploy_arn.txt`; left deployed for review -- `scripts/teardown.py` removes it)
- **Resources, all tagged/named `zeos-agentcore-demo`:** ECR repo
  `zeos-agentcore-demo`, IAM role `zeos-agentcore-demo-execution-role`,
  AgentCore Runtime agent `zeos_agentcore_demo`.
- **Idle cost:** AgentCore Runtime's direct/container billing is
  per-invocation and per-active-session compute, not a standing instance;
  an idle agent with no active session has no meaningful ongoing charge
  beyond the ECR image storage (a few MB). Left up for review; tear down with
  `scripts/teardown.py` when done.

## Licensing

ZEOS is **AGPL-3.0-only**. This repository (`wirjo/sample-ai-possibilities`)
is **MIT-0**. Those two facts are kept compatible the same way the whole
`zeos-on-aws` effort does it:

- **No ZEOS source is copied into this repository.** `zeos` is installed as an
  ordinary Python dependency, pinned to one commit, in both
  `requirements.txt` and `pyproject.toml`:
  `zeos @ git+https://github.com/metacognitionai/zeos.git@b912653b9f5aac84969bca43a152fb149b00dfb0`.
  The Dockerfile installs it the same way at build time (needs `git` in the
  build image for pip/uv to fetch it -- see `Dockerfile`).
- **The case** (`cases/edge_patrol/`) is original content written against
  ZEOS's public descriptor format (YAML frontmatter + markdown), not copied
  from any ZEOS demo.
- **`src/zeos_agentcore/machines/bedrock_claude_machine.py` is vendored**
  (copied, not referenced) from a sibling experiment in this *same*
  `wirjo/sample-ai-possibilities` repository --
  `experiments/zeos-on-aws/bedrock-machine/` on `feat/zeos-bedrock-machine`,
  also MIT-0 -- which landed while this AgentCore Runtime experiment was in
  progress. That is a same-license, same-repo copy, not a cross-license
  import, and it is itself new code against ZEOS's public
  `zeos.machine.seat`/`zeos.machine.abi` API (see that file's docstring for
  why it isn't a subclass of any ZEOS demo seat). Do not edit the vendored
  copy here -- fix it at the source and re-copy, so the two don't drift.

## Observability

Basic logging works today: every invocation's `logger.info()` lines
(`invocation: case=... machine=... stream=...`, plus `bedrock_agentcore`'s own
request/response logging) land in the AgentCore-managed CloudWatch log group
`/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT` -- see
`evidence/cloudwatch_sample.log` for a real excerpt.

**Not done yet, and the natural next step:** turn each *journal event* into
an OTEL span, not just a text log line, so a trace in AgentCore Observability
shows the kernel's own scheduling decisions (dispatch, preemption, spawn,
block boundary) as structured, queryable spans -- one span per
`zeos.core.events.Event`, nested under the invocation's trace, with the
event's own fields (`job`, `priority`, `descriptor`, ...) as span attributes.
`runner.run_case`'s `on_event` hook (currently unused; `Driver` already
supports it) is the right place to emit these.

## Next steps

1. **OTEL spans per journal event** (above) -- the highest-value remaining
   piece of the "AgentCore Observability watches ZEOS" story.
2. **AgentCore Policy at the Gateway, as the outer deterministic lock.** ZEOS
   enforces capability checks *inside* the kernel (pipe-boundary,
   principal-scoped -- see upstream `docs/ProjectDescription/NLI.md` and
   `MP-Protected-Mode.md`). AgentCore Gateway/Policy sits *outside* the
   process entirely and can refuse a tool call before it ever reaches this
   agent. The two are complementary, not redundant: Gateway Policy is the
   platform-level allow/deny list; ZEOS's capability table is what a
   compromised or confused job still cannot do even once a call is allowed
   through. Wiring a Gateway in front of this runtime, with a policy that
   mirrors (or deliberately narrows) the case's own `system/gates.yaml` /
   `principals.yaml`, is the natural next experiment.
3. **A real model-serving stack for full protected mode.** Both model seats
   here (`scripted`, `bedrock`) report synthetic attention --
   `DecodeResult.attention` is `None` either way (see "What's real vs.
   simulated" above). ZEOS's own `Implementation.md` names the target: a
   paged-KV serving stack that implements `zeos.machine.base.MachineBackend`
   for real, exposing actual per-block attention mass. The project's stated
   direction is **vLLM on EC2** -- self-hosted, so the mask/attention hooks
   `machine/base.py` defines can be wired to a real KV cache instead of
   simulated. That is the only way any of this experiment's integrity/paging
   mechanisms become evidence about *policy* rather than mechanism.
4. **Direct code deploy** (zip, not container) once the case/machine set
   stabilizes -- faster iteration, same `/invocations` contract, no ECR.
