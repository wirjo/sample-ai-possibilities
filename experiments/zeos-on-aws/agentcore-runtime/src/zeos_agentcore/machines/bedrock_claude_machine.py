"""``BedrockClaudeMachine`` -- a ZEOS ``CommandSeat`` that asks Amazon Bedrock
for each command, instead of the Anthropic direct API or a scripted tape.

Vendored (copied, not referenced) from a sibling experiment in the same
``wirjo/sample-ai-possibilities`` repository --
``experiments/zeos-on-aws/bedrock-machine/src/zeos_bedrock_machine/
bedrock_machine.py`` on the ``feat/zeos-bedrock-machine`` branch -- which
landed while this AgentCore Runtime experiment was in progress and is this
repo's actual seam-filler for ``machine="bedrock"`` (see
``zeos_agentcore.machines.bedrock_seam``). Both experiments are MIT-0; this is
a same-license, same-repo copy, not a cross-license import. Do not edit this
file here -- fix it at the source and re-vendor, so the two copies do not
drift.

Why this shape
--------------
ZEOS's own demo seats (``demo/counter/claude_machine.py`` and
``demo/coop-count/src/zeos_coop_count/claude.py`` in metacognitionai/zeos) call
the Anthropic API directly and live under ``demo/``, which the published ``zeos``
wheel does not ship -- only ``src/zeos`` is installable. So this file does not
subclass either of those; it is written fresh against the parts of the ``zeos``
package that *are* installable and public: ``zeos.machine.seat.CommandSeat``
(the generic "one command per turn" machine backend) and ``zeos.machine.abi``
(the small syscall vocabulary a job speaks). ``ClaudeSource`` in the demo is the
closest point of reference for *shape* -- a thing that turns a ``Turn`` into one
command -- but the prompts, the parsing glue and the retry/error handling below
are new code, not a copy.

What is different from the Anthropic-direct seats
---------------------------------------------------
- Client: ``anthropic.AnthropicBedrock`` instead of ``anthropic.Anthropic``. Same
  ``beta.messages.create`` call shape, same ``output_config={"effort": ...}``
  lever.
- Dropped: ``betas=["server-side-fallback-2026-07-01"], fallbacks="default"``.
  Confirmed live (2026-12-21) that Bedrock rejects this with
  ``400 Error code: 400 - {'message': 'fallbacks: Extra inputs are not
  permitted'}``. Server-side model fallback is an Anthropic-direct-API routing
  feature; Bedrock's equivalent is choosing a cross-region ("global."/"us.")
  inference profile up front, which is what ``model=`` does here instead.
- Model id: a Bedrock inference profile id (e.g. ``global.anthropic.claude-
  sonnet-5``), not an Anthropic model slug. Discover available ids with
  ``aws bedrock list-inference-profiles``.
- Everything else -- ``output_config``/``effort``, ``max_tokens``, refusal
  handling, retry count -- is unchanged, because it is supported identically on
  Bedrock (verified live; see the README's "Live-proven" section).

What stays simulated
---------------------
Bedrock's Converse/InvokeModel surface (and the Messages-compatible API this
client wraps) gives tokens and a stop reason, not KV-block masks or per-block
attention mass. So, exactly like ZEOS's own Anthropic-direct seat,
``DecodeResult.attention`` is always ``None`` here and only the synthetic
``attention_hint`` is populated -- protected-mode attention policy is unproven
by any run of this backend, Bedrock or otherwise. Full protected mode needs a
self-hosted serving stack (ZEOS's own target is vLLM) that exposes the paged-KV
hooks ``machine/base.py`` defines.
"""

from __future__ import annotations

from typing import Any

from anthropic import AnthropicBedrock
from zeos.machine.abi import SyscallABI, Verb
from zeos.machine.base import OpKind
from zeos.machine.seat import CommandSeat, Turn

__all__ = ["BedrockClaudeMachine", "COUNT_ABI", "DEFAULT_MODEL", "one_command"]

#: A cross-region ("global.") inference profile -- the one this package's live
#: run and this agent's own session both used on 2026-12-21. Swap for a
#: "us."-prefixed profile to pin to US regions, or any other id from
#: ``aws bedrock list-inference-profiles``.
DEFAULT_MODEL = "global.anthropic.claude-sonnet-5"

#: Bedrock's "effort" lever (``output_config.effort``). Medium is the same
#: choice ZEOS's own counter seat makes, for the same reason: a job mid-count
#: should keep counting rather than drift towards handing over early.
DEFAULT_EFFORT = "medium"

#: A deliberately small vocabulary for a counting case: speak a word, hand off
#: to a fresh instance of yourself, or finish. ``zeos.machine.abi.DEFAULT``
#: (say/write/read/exit, pipe-aware) is the right choice instead for a case that
#: moves data through pipes, e.g. a coop-count-style run.
COUNT_ABI = SyscallABI(
    verbs=(
        Verb("say", text=True, doc="speak one word of your count. No kernel effect"),
        Verb("spawn", OpKind.SPAWN, text=True, doc="hand off to a fresh instance of <name>"),
        Verb("exit", OpKind.EXIT, doc="finish this job"),
    ),
)

_SYSTEM = """\
You are a job running under ZEOS, a transformer operating system, with Claude on \
Amazon Bedrock in the model seat. Your context so far is shown to you each turn, \
starting with your goal.

Reply with exactly one command and nothing else -- no explanation, no quotes, no \
markdown. Every command ends with "{terminator}".

{commands}

Say nothing else. Issue the next command only; do not repeat a command you have \
already issued -- your issued commands are listed below the transcript each turn.\
"""

_LAST = 'Your last command was "{last}{terminator}" and the kernel has already acted on it.'
_ASK = "Your next command:"


def _system_prompt(abi: SyscallABI) -> str:
    return _SYSTEM.format(terminator=abi.terminator, commands=abi.prose())


def _prompt_for(turn: Turn, abi: SyscallABI) -> str:
    last = f"{_LAST.format(last=turn.last, terminator=abi.terminator)}\n\n" if turn.last else ""
    return f"Transcript:\n{turn.transcript}\n\n{last}{_ASK}"


def one_command(text: str, *, abi: SyscallABI) -> str:
    """Pull the single command out of a reply, or treat the whole reply as the
    (malformed) command if the vocabulary's terminator never appears.

    Mirrors the job ``abi.pattern()`` already does for any ABI-speaking seat;
    written here rather than imported because it is a three-line regex search,
    not something worth coupling two packages over.
    """
    match = abi.pattern().search(text)
    if match is None:
        return " ".join(text.split()) or "exit"
    return f"{match.group(1).lower()}{match.group(2).rstrip()}"


class BedrockClaudeMachine(CommandSeat):
    """A ZEOS ``MachineBackend`` that asks Amazon Bedrock Claude for every command.

    Construct it and hand it to ``zeos.core.kernel.Kernel(machine=...)`` exactly
    as you would ``ScriptedMachine`` or any other backend -- it satisfies the
    same ``MachineBackend`` protocol (``zeos.machine.base``) via its
    ``CommandSeat`` parent.

    This class is both the seat and its own ``CommandSource``: it passes
    itself to ``CommandSeat.__init__(source=self)``, so there is exactly one
    object to construct and import. ``next_command`` below is where the model
    call happens.

    Parameters
    ----------
    model:
        A Bedrock inference-profile id, e.g. ``"global.anthropic.claude-sonnet-5"``
        (cross-region, the default) or ``"us.anthropic.claude-sonnet-5"`` (US
        regions only). List what your account can reach with
        ``aws bedrock list-inference-profiles --region <region>``.
    aws_region:
        Region passed to ``anthropic.AnthropicBedrock``. ``None`` (the default)
        uses the ambient AWS credential chain's region (``AWS_REGION`` /
        ``AWS_DEFAULT_REGION`` / the active ``~/.aws/config`` profile). Pick a
        region where your chosen inference profile is reachable -- for a
        "global." profile that is broad; for a "us." profile it must be a US
        region.
    abi:
        The command vocabulary jobs in this case speak. Defaults to
        ``COUNT_ABI`` (say/spawn/exit); pass ``zeos.machine.abi.DEFAULT`` for a
        pipe-using case.
    effort:
        Bedrock's ``output_config.effort`` -- one of ``"low"``, ``"medium"``,
        ``"high"``. Default ``"medium"``, matching ZEOS's own counter seat.
    max_tokens:
        Per-call cap. 4096 by default -- ZEOS's own seats use the same number,
        because a model asked for "effort" can spend a meaningful share of it on
        hidden reasoning before the one visible command.
    max_retries:
        Passed to ``AnthropicBedrock``. A long run makes one call per command, so
        a transient 5xx or throttle landing mid-run is routine; the client's
        default of 2 gives up too early for that.
    client:
        Inject a pre-built ``AnthropicBedrock`` (or a test double with a
        compatible ``.beta.messages.create``) instead of letting this class build
        one. This is the seam the unit tests use to run with no AWS credentials
        and no network.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        aws_region: str | None = None,
        abi: SyscallABI = COUNT_ABI,
        block_size: int = 16,
        effort: str = DEFAULT_EFFORT,
        max_tokens: int = 4096,
        max_retries: int = 6,
        client: Any | None = None,
    ) -> None:
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._client = client if client is not None else AnthropicBedrock(
            aws_region=aws_region, max_retries=max_retries
        )
        super().__init__(source=self, abi=abi, block_size=block_size)

    # -- CommandSource ------------------------------------------------------

    def next_command(self, turn: Turn) -> str:
        """One Bedrock call, giving one command. Called by ``CommandSeat.decode``
        whenever a job has nothing pending to say."""
        response = self._client.beta.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            output_config={"effort": self._effort},
            system=_system_prompt(self.abi),
            messages=[{"role": "user", "content": _prompt_for(turn, self.abi)}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"Bedrock Claude refused to answer for job {turn.job}")
        text = next((block.text for block in response.content if block.type == "text"), None)
        if text is None:
            raise RuntimeError(
                f"no text in the Bedrock response for job {turn.job} "
                f"(stop_reason={response.stop_reason})"
            )
        return one_command(text.strip(), abi=self.abi)
