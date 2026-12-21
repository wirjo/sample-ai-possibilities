---
title: "ZEOS on Amazon Bedrock: a Bedrock Claude Seat for the ZEOS Transformer OS"
date: 2026-12-21
description: "ZEOS (metacognitionai/zeos) programs transformer-mediated systems the way real-time operating systems are programmed: a kernel scheduling jobs, pipes and interrupts, with a swappable model seat underneath. This experiment adds a seat that answers every job's turn with Claude on Amazon Bedrock instead of the Anthropic direct API, proves it live, and documents exactly where the simulation boundary still sits."
layout: "experiment"
difficulty: "medium"
source_folder: "experiments/zeos-on-aws/bedrock-machine"
tags:
  - "bedrock"
  - "claude"
  - "zeos"
  - "agents"
  - "operating-system"
  - "python"
technologies:
  - "Python 3.12+"
  - "Amazon Bedrock (Claude, cross-region inference profiles)"
  - "Anthropic Python SDK (AnthropicBedrock)"
  - "ZEOS (metacognitionai/zeos, AGPL-3.0-only, pip dependency)"
excerpt_separator: ""
---

{% raw %}
Swap the model seat under a real scheduler, and prove the swap live: Claude on
Amazon Bedrock driving [ZEOS](https://github.com/metacognitionai/zeos), a
"transformer operating system" where jobs are scheduled, preempted and resumed
by a kernel instead of by the model itself.

## Overview

ZEOS's own demos put a live model in the seat two ways: the Anthropic direct
API, or a local llama.cpp model. This experiment adds a third: Amazon Bedrock,
via `anthropic.AnthropicBedrock`. `BedrockClaudeMachine`
(`src/zeos_bedrock_machine/bedrock_machine.py`) is a `zeos.machine.seat.
CommandSeat` -- ZEOS's own public, pip-installable "one command per turn"
backend -- that asks Bedrock for each command a job issues. Hand it to
`Kernel(machine=...)` and the kernel cannot tell the difference between it and
any other seat, which is the point ZEOS itself makes about its own backend
interface.

A small original case (`cases/bedrock_count/`, two jobs that tally to three
and hand off to a fresh instance of themselves) runs against either a free,
deterministic scripted tape or the live Bedrock seat, through the same
`run_bedrock_count.py` entrypoint and the same command-parsing path either way.

## What you get

- `src/zeos_bedrock_machine/bedrock_machine.py` -- the importable
  `BedrockClaudeMachine` class.
- `cases/bedrock_count/` -- an original counting case, not a copy of ZEOS's own.
- `run_bedrock_count.py --machine {scripted,bedrock}` -- run it either way.
- `tests/` -- unit tests against a fake Bedrock client; `pytest` runs with no
  AWS credentials and no network.
- `evidence/live-run-2026-12-21.{txt,jsonl}` -- a trimmed human-readable log
  and the full raw journal from a real run against
  `global.anthropic.claude-sonnet-5` on Amazon Bedrock.

## How it works

1. `BedrockClaudeMachine` subclasses `zeos.machine.seat.CommandSeat` and
   supplies itself as that seat's `CommandSource`: one Bedrock
   `beta.messages.create` call per turn, parsed into the one command ZEOS's
   small syscall ABI expects (`say <word>;`, `spawn <name>;`, `exit;` for this
   case).
2. The kernel -- scheduling, pipes, segments, rings, eviction -- is untouched,
   real ZEOS, imported from a pinned commit of the upstream repository.
3. The same case, same seat class, same test suite exercises both a scripted
   tape (deterministic, free, good for CI) and live Bedrock (non-deterministic,
   real tokens, real latency) by swapping only the `CommandSource` driving the
   seat.

## Live-proven

Verified against a real AWS account on 2026-12-21, not just unit-tested:

- `AnthropicBedrock.beta.messages.create` reaches
  `global.anthropic.claude-sonnet-5` and `us.anthropic.claude-sonnet-5` and
  the "effort" output-control lever ZEOS's own seat relies on works
  identically on Bedrock.
- The Anthropic-direct seat's server-side-fallback beta
  (`betas=["server-side-fallback-2026-07-01"], fallbacks="default"`) does
  **not** work on Bedrock (`400 - fallbacks: Extra inputs are not permitted`)
  -- dropped, and documented, rather than silently papered over.
- A full run of `run_bedrock_count.py --machine bedrock`: 8 jobs, each
  tallying one-two-three and handing off to a fresh instance of itself, driven
  entirely by live Bedrock responses, 181 journal events over 80 token
  boundaries. See `evidence/` for the trimmed log and the full raw journal.

## What is real and what is simulated

Same boundary ZEOS's own `Implementation.md` draws for any API-backed seat:
scheduling, pipes, segments and the syscall effects a command has are real;
**attention mass is synthetic**, because Bedrock's Messages-compatible API (like
the Anthropic direct API) gives tokens and a stop reason, not KV-block masks.
Full protected mode needs a self-hosted serving stack exposing the paged-KV
hooks `zeos/machine/base.py` defines -- ZEOS's own stated target is vLLM. See
the experiment's `README.md` for the full table.

## Licensing

ZEOS is AGPL-3.0-only and is depended on here via a pinned `git+https://`
URL in `pyproject.toml` -- never vendored. This experiment's own code is part
of `sample-ai-possibilities` and carries its MIT-0 licence. See the
experiment's `README.md` for what that means if you redistribute the
combination.

## Limitations

- This pass proves the counter-style case; a coop-count-style pipe case was
  not attempted, though the seat is written to be ABI-agnostic (pass
  `abi=zeos.machine.abi.DEFAULT` for a pipe-using case) and should need no
  code changes beyond a new case.
- Non-deterministic by nature: a live model answering each turn means re-runs
  will not byte-match, the same as ZEOS's own Claude-backed demos.
{% endraw %}

<div class='source-links'>
  <a href='https://github.com/wirjo/sample-ai-possibilities/tree/feat/zeos-bedrock-machine/experiments/zeos-on-aws/bedrock-machine' class='btn btn-primary'>View on GitHub</a>
</div>
