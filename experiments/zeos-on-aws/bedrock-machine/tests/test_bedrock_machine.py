"""Unit tests for ``BedrockClaudeMachine`` -- no AWS credentials, no network.

A fake ``AnthropicBedrock``-shaped client is injected via the ``client=``
constructor parameter, so these exercise the real prompt-building, response
parsing and the real ZEOS kernel plumbing (``CommandSeat``, the syscall ABI,
``Kernel.tick``) against a scripted sequence of fake model replies.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from zeos.core.events import Event
from zeos.core.ids import ObjectName
from zeos.core.kernel import Kernel, KernelConfig
from zeos.core.pipes import PipeTable
from zeos.core.resources import ResourceTable
from zeos.core.vectors import VectorTable
from zeos.descriptor.loader import load_case
from zeos.world.store import WorldStore

from zeos_bedrock_machine import COUNT_ABI, BedrockClaudeMachine
from zeos_bedrock_machine.bedrock_machine import one_command

CASE_DIR = Path(__file__).resolve().parent.parent / "cases" / "bedrock_count"


def _text_response(text: str, *, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
    )


class FakeBedrockMessages:
    """Stands in for ``client.beta.messages``: returns replies off a queue."""

    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        if self._replies:
            return self._replies.pop(0)
        return _text_response("exit;")


class FakeBedrockClient:
    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.beta = SimpleNamespace(messages=FakeBedrockMessages(replies))


# -- one_command -----------------------------------------------------------


def test_one_command_extracts_a_well_formed_command() -> None:
    assert one_command("say one;", abi=COUNT_ABI) == "say one"


def test_one_command_strips_surrounding_chatter() -> None:
    assert one_command('Sure thing! "exit;" there we go.', abi=COUNT_ABI) == "exit"


def test_one_command_falls_back_when_no_terminator_present() -> None:
    # No terminator anywhere -- the seat gets back the flattened text, and
    # CommandSeat.words_of appends the terminator itself.
    assert one_command("I decline to answer", abi=COUNT_ABI) == "I decline to answer"


# -- BedrockClaudeMachine.next_command --------------------------------------


def test_next_command_calls_the_injected_client_and_parses_the_reply() -> None:
    client = FakeBedrockClient([_text_response("say one;")])
    machine = BedrockClaudeMachine(client=client)
    machine.create_context(job=1, descriptor="tally-a")  # type: ignore[arg-type]

    from zeos.machine.seat import Turn

    turn = Turn(job=1, descriptor="tally-a", transcript="goal: count to three", issued=0)  # type: ignore[arg-type]
    command = machine.next_command(turn)

    assert command == "say one"
    [call] = client.beta.messages.create.__self__.calls
    assert call["model"] == machine._model  # noqa: SLF001 -- whitebox on purpose
    assert call["output_config"] == {"effort": "medium"}
    assert "betas" not in call and "fallbacks" not in call  # confirmed unsupported on Bedrock
    assert "ZEOS" in call["system"]


def test_next_command_raises_on_refusal() -> None:
    client = FakeBedrockClient([_text_response("", stop_reason="refusal")])
    machine = BedrockClaudeMachine(client=client)
    machine.create_context(job=1, descriptor="tally-a")  # type: ignore[arg-type]

    from zeos.machine.seat import Turn

    turn = Turn(job=1, descriptor="tally-a", transcript="goal", issued=0)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="refused"):
        machine.next_command(turn)


def test_next_command_raises_when_no_text_block_present() -> None:
    client = FakeBedrockClient([SimpleNamespace(stop_reason="end_turn", content=[])])
    machine = BedrockClaudeMachine(client=client)
    machine.create_context(job=1, descriptor="tally-a")  # type: ignore[arg-type]

    from zeos.machine.seat import Turn

    turn = Turn(job=1, descriptor="tally-a", transcript="goal", issued=0)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="no text"):
        machine.next_command(turn)


# -- full kernel integration, one lap of one job -----------------------------


def test_full_kernel_run_with_a_scripted_fake_model() -> None:
    """Drives the real kernel over the real bedrock_count case, with
    BedrockClaudeMachine's model calls replaced by a scripted fake client --
    the same integration path --machine bedrock takes, minus the network."""
    bundle = load_case(CASE_DIR)
    replies = [
        _text_response("say one;"),
        _text_response("say two;"),
        _text_response("say three;"),
        _text_response("spawn tally-a;"),
        _text_response("exit;"),
    ]
    client = FakeBedrockClient(replies)
    machine = BedrockClaudeMachine(client=client)

    events: list[Event] = []
    world = WorldStore()
    kernel = Kernel(
        descriptors=bundle.descriptors,
        machine=machine,
        pipes=PipeTable(bundle.pipes),
        vectors=VectorTable(bundle.vectors),
        world=world,
        resources=ResourceTable(bundle.resources),
        platforms=bundle.platforms,
        principals=bundle.principals,
        gates=bundle.gates,
        journal_sink=events,
        config=KernelConfig(case=bundle.name, max_ticks=15),
    )
    for obj, value in sorted(bundle.world.items()):
        world.set(ObjectName(obj), value, at=kernel.clock)

    kernel.start()
    kernel.spawn("tally-a")  # type: ignore[arg-type]

    for tick in range(15):
        kernel.advance_time(tick * 1_000_000)
        runnable = kernel.tick()
        if not runnable:
            break

    decoded_text = " ".join(
        word for event in events if event.__class__.__name__ == "Decoded" for word in event.text
    )
    assert "one" in decoded_text and "two" in decoded_text and "three" in decoded_text

    kinds = [event.__class__.__name__ for event in events]
    assert "JobSpawned" in kinds or any("spawn" in k.lower() for k in kinds)
    assert any(getattr(event, "to_state", None) == "done" for event in events if hasattr(event, "to_state"))
