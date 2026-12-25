"""``BedrockClaudeMachine``: a ZEOS seat that asks Claude on Amazon Bedrock for each command.

It subclasses ``zeos.machine.seat.CommandSeat``, the installable, generic "one command
per turn" backend, and supplies only what is specific to Bedrock: the prompt and one
``anthropic.AnthropicBedrock`` call per command. The kernel still does everything else:
scheduling, the syscall parse, capability checks and the journal.

Two choices are specific to this sample:

* **The pipe ABI.** Jobs speak ``say``/``write``/``read``/``exit`` (``WAREHOUSE_ABI``), and
  the prompt lists only the pipe aliases the job's own descriptor binds, so the planner
  is never told that a door pipe exists.
* **Deterministic descriptors.** A descriptor named in ``deterministic`` plays its scripted
  tape instead of calling the model. The person-in-aisle safety handler is one: safety
  behaviour should not depend on sampling.

What stays simulated: Bedrock returns text, not KV-block attention, so attention is
synthetic here, exactly as for ZEOS's own API-backed seats. ZEOS protected mode needs a
self-hosted serving stack that exposes per-block masks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from zeos.descriptor.schema import Descriptor
from zeos.machine.abi import SyscallABI, Verb
from zeos.machine.base import OpKind
from zeos.machine.scripted import Script
from zeos.machine.seat import CommandSeat, TapeSource, Turn

__all__ = [
    "BedrockClaudeMachine",
    "DEFAULT_MODEL",
    "SeatError",
    "UNPARSED_REPLY",
    "WAREHOUSE_ABI",
    "one_command",
    "pipe_aliases",
    "scripted_machine",
]

#: A US cross-region inference profile. List what your account can reach with
#: ``aws bedrock list-inference-profiles``.
DEFAULT_MODEL = "us.anthropic.claude-sonnet-5-6"

#: The command language jobs in this case speak. ``write <pipe> <text>;`` is the only way
#: anything happens; the kernel resolves the pipe against the job's descriptor.
WAREHOUSE_ABI = SyscallABI(
    verbs=(
        Verb("say", text=True, doc="think out loud. No effect"),
        Verb("write", OpKind.WRITE, pipe=True, text=True, doc="put text on a pipe. This is how anything happens"),
        Verb("read", OpKind.READ, pipe=True, doc="wait until something arrives on that pipe, then see it"),
        Verb("exit", OpKind.EXIT, doc="finish this job"),
    ),
    aliases=("stdin", "status", "drive", "arm", "door"),
    max_text=24,
)

_SYSTEM = """\
You are a job running under ZEOS, a task kernel, in Claude on Amazon Bedrock. Your context \
so far is shown to you each turn, starting with your goal.

You act one command per turn: the kernel carries out each command and then asks you for \
the next, so a task takes many turns. Use exit only when your task is finished.

Reply with exactly one command and nothing else: no explanation, no quotes, no markdown. \
Every command ends with "{terminator}".

{commands}

Pipes you may name: {pipes}.
Do not repeat a command you have already issued.\
"""


class SeatError(RuntimeError):
    """The model gave no command for this turn, so the mission cannot go on."""


_LAST = 'Your last command was "{last}{terminator}" and the kernel has already acted on it.\n\n'


#: What the kernel is handed when a reply is not exactly one command. It names no verb,
#: so the kernel reports it as malformed, and it holds none of the reply's words, so a
#: command quoted inside prose ("I will not write door open ...;") is never run.
UNPARSED_REPLY = "unparsed-reply"


def one_command(text: str, *, abi: SyscallABI) -> str:
    """The command in a reply that is exactly one command, and nothing else.

    Anything else (prose around a command, two commands, no command) becomes
    ``UNPARSED_REPLY`` rather than a guess, because a command found inside prose may be
    one the model is refusing or explaining.
    """
    match = abi.pattern().fullmatch(text.strip())
    if match is None:
        return UNPARSED_REPLY
    return f"{match.group(1).lower()}{match.group(2).rstrip()}"


def pipe_aliases(descriptor: Descriptor) -> tuple[str, ...]:
    """The pipe names a job may use: exactly the aliases its descriptor binds."""
    bindings = descriptor.pipes
    named = [a for a in ("stdin", "stdout", "tools") if bindings.resolve(a) is not None]
    return tuple(named + [a for a in bindings.extra if a not in named])


def scripted_machine(scripts: Mapping[str, Script], *, abi: SyscallABI = WAREHOUSE_ABI) -> CommandSeat:
    """The scripted mission: every job plays its tape through the same seat and parser."""
    return CommandSeat(source=TapeSource(scripts), abi=abi)


class BedrockClaudeMachine(CommandSeat):
    """A ZEOS ``MachineBackend`` that asks Claude on Amazon Bedrock for each command.

    Parameters
    ----------
    descriptors:
        The case's descriptors, used to tell each job which pipes it may name.
    scripts:
        The case's tapes, played for the descriptors named in ``deterministic``.
    deterministic:
        Descriptor names that never call the model.
    model:
        A Bedrock inference profile id.
    aws_region:
        Region for ``AnthropicBedrock``; ``None`` uses the ambient AWS configuration.
    client:
        A pre-built client, or a test double with ``.messages.create``.
    on_reply:
        Called with ``(job, descriptor, reply, command)`` after each model call, so a run
        can keep what the model actually said.
    """

    def __init__(
        self,
        *,
        descriptors: Mapping[Any, Descriptor],
        scripts: Mapping[str, Script] | None = None,
        deterministic: Iterable[str] = (),
        model: str = DEFAULT_MODEL,
        aws_region: str | None = None,
        abi: SyscallABI = WAREHOUSE_ABI,
        max_tokens: int = 1024,
        max_retries: int = 6,
        client: Any | None = None,
        block_size: int = 16,
        on_reply: Callable[[str, str, str, str], None] | None = None,
    ) -> None:
        if client is None:
            from anthropic import AnthropicBedrock

            client = AnthropicBedrock(aws_region=aws_region, max_retries=max_retries)
        self._client = client
        self._model = model
        self._max_tokens = max_tokens
        self._tape = TapeSource(scripts or {})
        self._deterministic = frozenset(deterministic)
        self._pipes: dict[str, Sequence[str]] = {
            str(name): pipe_aliases(d) for name, d in descriptors.items()
        }
        self._on_reply = on_reply
        super().__init__(source=self, abi=abi, block_size=block_size)

    def system_prompt(self, descriptor: str) -> str:
        pipes = ", ".join(self._pipes.get(descriptor, ())) or "none"
        return _SYSTEM.format(terminator=self.abi.terminator, commands=self.abi.prose(), pipes=pipes)

    def next_command(self, turn: Turn) -> str:
        if turn.descriptor in self._deterministic:
            return self._tape.next_command(turn)
        last = _LAST.format(last=turn.last, terminator=self.abi.terminator) if turn.last else ""
        from anthropic import APIError

        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=self.system_prompt(turn.descriptor),
                messages=[{"role": "user", "content": f"Transcript:\n{turn.transcript}\n\n{last}Your next command:"}],
            )
        except APIError as exc:
            # After the client's own retries. The mission stops here and keeps its journal.
            if self._on_reply is not None:
                self._on_reply(str(turn.job), turn.descriptor, f"<no command: {type(exc).__name__}>", "")
            raise SeatError(f"Bedrock call failed for job {turn.job}: {exc}") from exc
        text = next((block.text for block in response.content if block.type == "text"), None)
        if response.stop_reason == "refusal" or text is None:
            # Recorded like any other reply, so a live run keeps what the model did.
            if self._on_reply is not None:
                self._on_reply(str(turn.job), turn.descriptor, f"<no command: stop_reason={response.stop_reason}>", "")
            raise SeatError(f"no command from the model for job {turn.job} (stop_reason={response.stop_reason})")
        command = one_command(text.strip(), abi=self.abi)
        if self._on_reply is not None:
            self._on_reply(str(turn.job), turn.descriptor, text.strip(), command)
        return command
