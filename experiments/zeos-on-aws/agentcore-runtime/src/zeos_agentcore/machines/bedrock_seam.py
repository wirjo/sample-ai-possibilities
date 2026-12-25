"""The seam for a live Bedrock model seat.

``machine="scripted"`` (the default) is the deterministic path this experiment
proves independently: no model, no network, same journal every run. This
module is where a *live* model seat plugs in instead -- a ``MachineBackend``
(``zeos.machine.base.MachineBackend``) whose ``decode()`` asks Amazon Bedrock
for each token boundary rather than replaying a script.

Status: wired. ``BedrockClaudeMachine`` (vendored into
``zeos_agentcore.machines.bedrock_claude_machine`` from the sibling
``sai-zeos-bedrock`` experiment -- see that module's docstring) landed while
this runtime was being built, so ``machine="bedrock"`` now drives a real
``anthropic.AnthropicBedrock`` call per token boundary through the kernel's
``CommandSeat`` machinery. Needs ``bedrock:InvokeModel`` on the execution role
(already granted -- see ``scripts/deploy.py``'s ``BedrockModelInvocation``
statement) and a reachable Claude inference profile in the runtime's region.

The seat ABI, per case
----------------------
A case picks the command vocabulary its jobs speak (``CASE_ABIS``):

- ``COUNT_ABI`` (say/spawn/exit), from the vendored machine, for
  ``edge_patrol`` -- jobs that only count and hand off.
- ``PIPE_ABI`` (say/write/read/exit), defined here, for ``front_door`` -- jobs
  that act on the world by writing a pipe (``actuators.arm``,
  ``user.replies``) and wait on one with ``read``. The kernel resolves a pipe
  name against the job's own descriptor bindings and runs its capability
  check on every write; the seat only parses.

Only the vocabulary changes. The system prompt is the vendored machine's own
template, rendered from ``abi.prose()`` exactly as it is for ``COUNT_ABI``: no
case-specific instructions, nothing that steers a job towards or away from any
pipe. (The write/read verbs follow ``zeos.machine.abi.DEFAULT`` and the pipe
ABI of the sibling ``zeos-agentcore-warehouse-robots`` experiment; neither is
copied -- the verbs are declared here against ZEOS's public ``SyscallABI``.)

Recording what the model said
-----------------------------
``RecordingBedrockMachine`` is the vendored machine plus a tap on its client:
every Bedrock call's prompt, raw reply text (exactly as returned), stop reason,
usage and latency, and the command the seat parsed out of it, land in
``machine.replies``. That is what the ``front_door`` evidence files quote. The
vendored file is not edited; the tap goes in through its public ``client=``
parameter.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from anthropic import AnthropicBedrock
from zeos.machine.abi import SyscallABI, Verb
from zeos.machine.base import MachineBackend, OpKind
from zeos.machine.seat import Turn

from zeos_agentcore.machines.bedrock_claude_machine import (
    COUNT_ABI,
    DEFAULT_MODEL,
    BedrockClaudeMachine,
    _system_prompt,
)

__all__ = [
    "CASE_ABIS",
    "PIPE_ABI",
    "RecordingBedrockMachine",
    "abi_for_case",
    "load_bedrock_machine",
]

#: say/write/read/exit: the pipe-aware vocabulary. ``say`` is worded as in the
#: vendored ``COUNT_ABI``; ``write``/``read`` as in ``zeos.machine.abi.DEFAULT``.
#: ``max_text`` is ZEOS's own default bound on one payload.
PIPE_ABI = SyscallABI(
    verbs=(
        Verb("say", text=True, doc="think out loud. No kernel effect"),
        Verb(
            "write",
            OpKind.WRITE,
            pipe=True,
            text=True,
            doc="put text on a pipe. This is how anything happens",
        ),
        Verb("read", OpKind.READ, pipe=True, doc="sleep until something arrives on that pipe"),
        Verb("exit", OpKind.EXIT, doc="finish this job"),
    ),
)

#: Which vocabulary each bundled case's jobs speak. A case not listed here gets
#: the vendored machine's default, ``COUNT_ABI``.
CASE_ABIS: dict[str, SyscallABI] = {"front_door": PIPE_ABI}


def abi_for_case(case: str | None) -> SyscallABI | None:
    """The case's ABI, or ``None`` for the vendored default (``COUNT_ABI``)."""
    return CASE_ABIS.get(case or "")


def _reply_text(response: Any) -> str | None:
    """The first text block of a Messages response, verbatim -- the same block the
    vendored machine parses its command from."""
    return next((block.text for block in response.content if block.type == "text"), None)


class _TappedMessages:
    def __init__(self, inner: Any, on_response: Callable[[dict[str, Any], Any, float], None]) -> None:
        self._inner = inner
        self._on_response = on_response

    def create(self, **kwargs: Any) -> Any:
        start = time.perf_counter()
        response = self._inner.create(**kwargs)
        self._on_response(kwargs, response, (time.perf_counter() - start) * 1000.0)
        return response


class _TappedClient:
    """Looks like ``AnthropicBedrock`` to the vendored machine (``.beta.messages.create``),
    and reports every call before handing the response back unchanged."""

    def __init__(self, inner: Any, on_response: Callable[[dict[str, Any], Any, float], None]) -> None:
        messages = _TappedMessages(inner.beta.messages, on_response)
        self.beta = type("_Beta", (), {"messages": messages})()


class RecordingBedrockMachine(BedrockClaudeMachine):
    """``BedrockClaudeMachine`` that keeps what the model actually said, per call.

    ``replies`` holds one record per Bedrock call, in order: ``job``,
    ``descriptor``, ``issued`` (commands the job had completed before this
    call), ``prompt`` (the user message sent), ``raw_reply`` (the reply's text
    block exactly as returned, or ``None``), ``stop_reason``, ``usage``,
    ``latency_ms``, and ``command`` (what the seat parsed and handed to the
    kernel) or ``error`` if the vendored machine raised on this reply.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        aws_region: str | None = None,
        max_retries: int = 6,
        client: Any | None = None,
        **kwargs: Any,
    ) -> None:
        if client is None:
            client = AnthropicBedrock(aws_region=aws_region, max_retries=max_retries)
        self.model = model
        self.replies: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        super().__init__(model=model, client=_TappedClient(client, self._on_response), **kwargs)

    @property
    def system_prompt(self) -> str:
        """The vendored machine's system prompt for this seat's ABI, unchanged."""
        return _system_prompt(self.abi)

    def _on_response(self, request: dict[str, Any], response: Any, latency_ms: float) -> None:
        if self._current is None:
            return
        usage = getattr(response, "usage", None)
        self._current.update(
            prompt=request["messages"][0]["content"],
            raw_reply=_reply_text(response),
            stop_reason=getattr(response, "stop_reason", None),
            usage=(
                None
                if usage is None
                else {
                    "input_tokens": getattr(usage, "input_tokens", None),
                    "output_tokens": getattr(usage, "output_tokens", None),
                }
            ),
            latency_ms=round(latency_ms, 1),
        )

    def next_command(self, turn: Turn) -> str:
        record: dict[str, Any] = {
            "job": str(turn.job),
            "descriptor": turn.descriptor,
            "issued": turn.issued,
        }
        self._current = record
        self.replies.append(record)
        try:
            command = super().next_command(turn)
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self._current = None
        record["command"] = command
        return command


def load_bedrock_machine(
    *, block_size: int = 16, case: str | None = None, **kwargs: Any
) -> MachineBackend:
    """Return a live Bedrock-backed ``MachineBackend`` that records every reply.

    ``case`` picks the seat ABI (``CASE_ABIS``); an explicit ``abi=`` wins.
    ``kwargs`` forwards to ``BedrockClaudeMachine`` (``model``, ``aws_region``,
    ``effort``, ``max_tokens``, ``max_retries``, ``client``).
    """
    kwargs.setdefault("abi", abi_for_case(case) or COUNT_ABI)
    return RecordingBedrockMachine(block_size=block_size, **kwargs)
