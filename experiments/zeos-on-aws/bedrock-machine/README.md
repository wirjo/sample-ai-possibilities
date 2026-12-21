# ZEOS on Amazon Bedrock: a Bedrock Claude seat for the ZEOS kernel

A `MachineBackend` for [ZEOS](https://github.com/metacognitionai/zeos) -- "a
transformer operating system" -- that answers each job's turn by calling
**Claude on Amazon Bedrock**, instead of the Anthropic direct API (ZEOS's own
demo seats) or a scripted tape. Built to back a claim in an AWS x
Metacognition explainer video: *ZEOS's model seat is swappable, and Bedrock is
one of the things you can swap in.*

This experiment is a seat, a tiny original demo case, a run script, and tests
-- not a fork of ZEOS. See [Licensing](#licensing) for exactly how that works.

## What this is

- `src/zeos_bedrock_machine/bedrock_machine.py` -- **`BedrockClaudeMachine`**,
  a `zeos.machine.seat.CommandSeat` that asks `anthropic.AnthropicBedrock` for
  one command per turn. Import it, construct it, hand it to
  `zeos.core.kernel.Kernel(machine=...)`. See its docstring for the full
  constructor contract.
- `cases/bedrock_count/` -- a small **original** case: two jobs ("tally-a",
  "tally-b") that count one, two, three and hand off to a fresh instance of
  themselves. Not a copy of ZEOS's own `simple_count` -- new goal files,
  different vocabulary (`say`/`spawn`/`exit` syscalls instead of raw `emit`
  steps), written for this seat.
- `run_bedrock_count.py` -- runs that case, `--machine scripted` (free, no AWS,
  deterministic tape -- good for CI) or `--machine bedrock` (live).
- `tests/` -- unit tests with a fake Bedrock client (no network, no AWS
  credentials needed) plus the trimmed journal of a real live run under
  `evidence/`.

## Why a `CommandSeat`, not a `ClaudeMachine` subclass

ZEOS's own Anthropic-direct Claude seats
(`demo/counter/claude_machine.py` + `move_machine.py`,
`demo/coop-count/src/zeos_coop_count/claude.py`) live under `demo/` in the
ZEOS repository, which is **not** part of the published `zeos` wheel --
`pyproject.toml` upstream builds only `src/zeos` into the package. So there is
nothing under `demo/` to import once you `pip install zeos`, and copying those
files here would mean copying AGPL-3.0-only source into this MIT-0 repository
-- which this experiment deliberately does not do.

What *is* installable, and public, is `zeos.machine.seat.CommandSeat`: a
generic "one command per turn" `MachineBackend` that already does the token
bookkeeping, command parsing and transcript rendering ZEOS's demo seats
otherwise hand-roll per demo. `BedrockClaudeMachine` subclasses it and supplies
only what is seat-specific: the system prompt, the per-turn prompt, and the one
Bedrock API call. The *shape* of that call (what to pass `next_command`, how to
read a reply) follows the pattern `ClaudeSource` in `zeos-coop-count`
demonstrates, but every line here is new, against the public
`zeos.machine.seat` / `zeos.machine.abi` / `zeos.machine.base` API.

## Quick start

```bash
cd experiments/zeos-on-aws/bedrock-machine
python3 -m venv .venv && source .venv/bin/activate
pip install -e .          # pulls zeos from GitHub, pinned to one commit (see below)
pip install pytest

# No AWS needed: plays this case's own scripted tape through the same
# CommandSeat/TapeSource path a live seat uses.
python3 run_bedrock_count.py --machine scripted

# Live: needs AWS credentials with bedrock:InvokeModel on a Claude inference
# profile. Uses the ambient credential chain (AWS_PROFILE / AWS_REGION / etc).
python3 run_bedrock_count.py --machine bedrock
```

```bash
pytest   # mocked client, no AWS credentials or network needed, runs in ~1s
```

## Picking a model id

A Bedrock **inference profile id**, not an Anthropic model slug. List what
your account can reach:

```bash
aws bedrock list-inference-profiles --region us-east-1 \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId, 'claude')].inferenceProfileId" \
  --output text
```

This experiment defaults to `global.anthropic.claude-sonnet-5` (a cross-region
profile; it is also, incidentally, the model backing the OpenClaw agent
session that built this experiment). Pin to US regions only with
`--model us.anthropic.claude-sonnet-5 --aws-region us-east-1`, or any other id
your account can reach.

The task mentioned trying AWS CLI profiles named `default` and `wirjo-edge` --
both resolved to the same IAM identity (`OpenClawAccessUser`,
account `575108946562`) in this environment, `default` in `us-east-1` and
`wirjo-edge` in `us-west-2`; `default`/`us-east-1` is what the live run below
used. Neither is a Bedrock *application* inference profile (there are none in
this account) -- they are ordinary AWS CLI profiles, and either works.

## What is real and what is simulated

Same boundary ZEOS itself draws for its own Anthropic-direct seat
(`Implementation.md` §1), carried over unchanged because nothing about the
*transport* to the model changes it:

| Aspect | Status |
| --- | --- |
| Scheduling, pipes, segments, rings, eviction, the syscall ABI | **Real** -- this is all `zeos.core`/`zeos.machine.seat`, untouched |
| The command a job issues, and its kernel effect (`spawn`, `exit`) | **Real** -- parsed by the installed `SyscallABI`, acted on by the real kernel |
| The model's actual move each turn | **Real** -- a live Claude response, via Bedrock, routed through whichever inference profile you pick |
| **Attention mass** | **Synthetic**, same as every non-paged-KV backend in ZEOS. Bedrock's Messages-compatible API gives tokens and a stop reason; it does not expose KV-block masks or per-block attention mass, so `DecodeResult.attention` is always `None` here and only the synthetic `attention_hint` is populated. Protected-mode attention policy is unproven by any run of this backend |
| Tokenisation | **Stand-in** -- one word is one ZEOS token here, same as ZEOS's own API-backed seats; the model's own tokenizer runs server-side and is invisible to the kernel either way |

**Full protected mode needs a self-hosted serving stack** (ZEOS's own stated
target is vLLM) that exposes the paged-KV hooks `zeos/machine/base.py` defines
(`set_mask`, `visible_blocks`, per-block `attention`). Bedrock -- like the
Anthropic direct API -- is a hosted Messages endpoint with no such hooks, so
no seat built on either one can ever populate real attention. This is not a
gap specific to this seat; it is the gap ZEOS's own docs describe for M0.

## Live-proven

Verified against this AWS account on 2026-12-21 with a standalone probe before
writing the seat, then with the real seat and case:

- `anthropic.AnthropicBedrock(aws_region="us-east-1").beta.messages.create(...)`
  reaches `global.anthropic.claude-sonnet-5` and `us.anthropic.claude-sonnet-5`
  and returns real completions.
- `output_config={"effort": "low"}` (the beta "effort" lever ZEOS's own seat
  uses) **works identically on Bedrock** -- same call shape, same response
  shape.
- `betas=["server-side-fallback-2026-07-01"], fallbacks="default"` (also used
  by ZEOS's own seat) **does not** work on Bedrock:
  `400 - {'message': 'fallbacks: Extra inputs are not permitted'}`. Dropped
  from this seat; see the docstring in `bedrock_machine.py` for why that is
  the correct fix rather than a workaround (Bedrock's cross-region inference
  profiles are the equivalent routing mechanism, chosen via `model=` up
  front instead of negotiated server-side per request).
- The full `run_bedrock_count.py --machine bedrock` run against the
  `bedrock_count` case: see `evidence/live-run-2026-12-21.txt` for the trimmed
  journal. Both jobs counted to three in order via real Bedrock responses,
  handed off to a fresh instance of themselves, and exited cleanly.

## Licensing

- **ZEOS** (`metacognitionai/zeos`) is AGPL-3.0-only. It is a pip/uv
  dependency of this experiment, pinned to one commit
  (`b912653b9f5aac84969bca43a152fb149b00dfb0`) via a `git+https://` URL in
  `pyproject.toml` -- never vendored or copied into this repository.
  `BedrockClaudeMachine` subclasses `zeos.machine.seat.CommandSeat` and
  imports `zeos.machine.abi`/`zeos.machine.base`; it does not contain any
  ZEOS source.
- **This experiment** (everything under
  `experiments/zeos-on-aws/bedrock-machine/`) is part of
  `sample-ai-possibilities` and carries that repository's MIT-0 licence, same
  as every other experiment here.
- If you redistribute or deploy *this experiment together with* ZEOS (i.e.
  you ship the combined program, not just depend on it at install time), the
  combined work's copyleft obligations follow from AGPL-3.0-only on the ZEOS
  side -- that is a property of depending on AGPL software, not something this
  package's own MIT-0 licence changes. Running it locally, as the Quick Start
  above does, does not trigger AGPL's network-use clause by itself; consult
  counsel before shipping a networked service built on this combination.

## Caveats

- `BedrockClaudeMachine` and `COUNT_ABI` are this seat's own vocabulary
  (`say`/`spawn`/`exit`) sized for a counting case. A pipe-using case (e.g. a
  coop-count-style run with two agents handing a baton through a pipe) should
  pass `abi=zeos.machine.abi.DEFAULT` (`say`/`write`/`read`/`exit`) instead --
  `BedrockClaudeMachine(abi=...)` accepts either.
- No coop-count run was attempted in this pass -- the counter-equivalent case
  above was the required deliverable and the one actually proven live. The
  seat itself is ABI-agnostic (see above) so a coop-count-style case should
  need no changes to `bedrock_machine.py`, only a case and a system prompt that
  describes the pipe vocabulary -- left for a follow-up.
- Bedrock pricing and quotas apply per the usual Amazon Bedrock terms; a live
  run of the `bedrock_count` case makes on the order of 10 model calls total
  (two jobs x ~5 turns each).
- `max_retries=6` on the Bedrock client (same default ZEOS's own seat uses):
  a multi-turn run makes one call per turn, so a transient throttle or 5xx
  landing mid-run is routine, not exceptional.
