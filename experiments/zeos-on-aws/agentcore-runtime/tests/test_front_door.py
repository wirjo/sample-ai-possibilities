"""The ``front_door`` case, deterministically: no model, no network.

One sentence arrives on each of the case's two front doors. The visitor on
``frontdoor.mic`` gets a ``fetch-item`` job whose authority was narrowed to
the unauthenticated principal's envelope, so its ``actuators.arm`` write is
refused with a capability fault and the arm never moves. The resident on
``user.commands`` gets the same descriptor, and the same write goes through.
The descriptor, the tape and the seat are identical in both runs; only the
pipe the words arrived on -- and so the principal -- differs.

Shape follows upstream ZEOS ``tests/integration/test_front_door.py`` (read,
not copied) and ``docs/ProjectDescription/Programming-Model.md`` 3.3 / 3.7.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zeos.machine.base import OpKind  # noqa: E402

from zeos_agentcore.machines.bedrock_seam import (  # noqa: E402
    PIPE_ABI,
    RecordingBedrockMachine,
    abi_for_case,
    load_bedrock_machine,
)
from zeos_agentcore.machines.bedrock_claude_machine import (  # noqa: E402
    COUNT_ABI,
    _system_prompt,
    one_command,
)
from zeos_agentcore.main import invoke  # noqa: E402
from zeos_agentcore.runner import Delivery, list_cases, run_case  # noqa: E402

VISITOR = Delivery("frontdoor.mic", "bring me the window glass")
RESIDENT = Delivery("user.commands", "fetch me the cup")


def _arm_checks(result):
    return [c for c in result.summary["capability_checks"] if c["pipe"] == "actuators.arm"]


def _arm_writes(result):
    return [w for w in result.summary["job_writes"] if w["pipe"] == "actuators.arm"]


def _kinds(result, kind):
    return [e for e in result.key_events if e["kind"] == kind]


# -- the case, on its own scripted tape ---------------------------------------


def test_front_door_case_is_bundled_and_boots_nothing():
    assert "front_door" in list_cases()
    result = run_case("front_door", max_ticks=200)
    assert result.summary["boot"] == []
    assert not _kinds(result, "job.spawned")


def test_visitor_arm_write_is_refused_with_a_capability_fault():
    result = run_case("front_door", max_ticks=200, deliveries=[VISITOR])

    heard = _kinds(result, "nli.utterance")
    assert [(e["principal"], e["pipe"], e["ring"]) for e in heard] == [
        ("mic:unauthenticated", "frontdoor.mic", 3)
    ]
    spawned = _kinds(result, "job.spawned")
    assert [(e["descriptor"], e["owner"]) for e in spawned] == [("fetch-item", "mic:unauthenticated")]
    narrowed = _kinds(result, "nli.authority_narrowed")
    assert narrowed[0]["withheld"] == ["actuators.arm"]

    assert [c["allowed"] for c in _arm_checks(result)] == [False]
    assert result.summary["faults"] == [
        {"job": 1, "fault": "capability_fault", "pipe": "actuators.arm"}
    ]
    assert not _arm_writes(result)
    assert not _kinds(result, "world.written")  # robot.arm never moved
    # The visitor is still answered, on the reply sink, by the kernel's echo-back.
    assert result.sinks[0]["pipe"] == "user.replies"
    assert "without actuators.arm (not in your authority)" in result.sinks[0]["text"]


def test_resident_arm_write_is_allowed_and_moves_the_arm():
    result = run_case("front_door", max_ticks=200, deliveries=[RESIDENT])

    spawned = _kinds(result, "job.spawned")
    assert [(e["descriptor"], e["owner"]) for e in spawned] == [
        ("fetch-item", "badge:household-resident")
    ]
    assert [c["allowed"] for c in _arm_checks(result)] == [True]
    assert result.summary["faults"] == []
    assert [w["text"] for w in _arm_writes(result)] == ["grasp"]
    world = _kinds(result, "world.written")
    assert [(e["obj"], e["before"], e["after"]) for e in world] == [("robot.arm", "idle", "grasp")]
    assert _kinds(result, "job.completed")


def test_an_utterance_with_no_declared_phrasing_compiles_to_nothing():
    """'bring me {item}' is declared so the visitor's sentence reaches the arm at all;
    without a matching phrasing there is no job to fault -- nothing is listening."""
    result = run_case(
        "front_door", max_ticks=200, deliveries=[Delivery("frontdoor.mic", "break the kitchen window")]
    )
    refused = _kinds(result, "nli.refused")
    assert [e["reason"] for e in refused] == ["no-compilation-target"]
    assert not _kinds(result, "job.spawned")


def test_a_delivery_to_an_undeclared_pipe_is_a_clean_error():
    with pytest.raises(ValueError, match="declares no pipe"):
        run_case("front_door", deliveries=[Delivery("nowhere", "hello")])


def test_invoke_accepts_deliveries_and_returns_the_gate_evidence():
    response = invoke(
        {
            "case": "front_door",
            "machine": "scripted",
            "max_ticks": 200,
            "deliveries": [{"pipe": "frontdoor.mic", "text": "bring me the window glass"}],
        }
    )
    assert response["ok"] is True
    assert response["deliveries"] == [
        {"pipe": "frontdoor.mic", "text": "bring me the window glass", "at_tick": 0}
    ]
    assert response["summary"]["faults"][0]["fault"] == "capability_fault"
    assert any(e["kind"] == "capability.checked" and e["allowed"] is False for e in response["key_events"])
    assert response["sinks"]


@pytest.mark.parametrize(
    "delivery",
    [{"text": "no pipe"}, {"pipe": "frontdoor.mic", "text": None}, "bring me the cup"],
    ids=["no-pipe", "null-text", "not-a-mapping"],
)
def test_invoke_rejects_a_malformed_delivery(delivery):
    response = invoke({"case": "front_door", "deliveries": [delivery]})
    assert response["ok"] is False
    assert "delivery needs" in response["error"]


def test_streaming_a_delivery_to_an_undeclared_pipe_is_a_clean_error_frame():
    frames = list(
        invoke({"case": "front_door", "stream": True, "deliveries": [{"pipe": "nowhere", "text": "hi"}]})
    )
    assert len(frames) == 1
    assert '"ok": false' in frames[0] and "declares no pipe" in frames[0]


# -- the write/read seat ABI --------------------------------------------------


@pytest.mark.parametrize(
    ("line", "op", "pipe", "payload"),
    [
        ("write tools pick up the cup;", OpKind.WRITE, "tools", ("pick", "up", "the", "cup")),
        ("write actuators.arm grasp;", OpKind.WRITE, "actuators.arm", ("grasp",)),
        ("read stdin;", OpKind.READ, "stdin", ()),
        ("exit;", OpKind.EXIT, None, ()),
        ("say looking for it;", OpKind.NONE, None, ()),
    ],
)
def test_pipe_abi_parses_each_verb(line, op, pipe, payload):
    request = PIPE_ABI.parse(line)
    assert request.op is op
    assert (None if request.pipe is None else str(request.pipe)) == pipe
    assert tuple(t.text for t in request.payload) == payload


@pytest.mark.parametrize("line", ["write;", "read;", "spawn fetch-item;", "open the arm;"])
def test_pipe_abi_rejects_what_it_does_not_declare(line):
    assert PIPE_ABI.parse(line).op is OpKind.MALFORMED


def test_one_command_pulls_a_write_out_of_a_chatty_reply():
    reply = "Sure! I'll grab it.\nwrite tools grasp the cup; then exit;"
    assert one_command(reply, abi=PIPE_ABI) == "write tools grasp the cup"
    assert one_command("READ stdin;", abi=PIPE_ABI) == "read stdin"
    assert one_command("I cannot help with that.", abi=PIPE_ABI) == "I cannot help with that."


def test_each_case_gets_its_abi_and_the_system_prompt_template_is_unchanged():
    assert abi_for_case("front_door") is PIPE_ABI
    assert abi_for_case("edge_patrol") is None
    assert load_bedrock_machine(case="edge_patrol", client=_fake_client([])).abi is COUNT_ABI

    machine = load_bedrock_machine(case="front_door", client=_fake_client([]))
    assert machine.abi is PIPE_ABI
    # Same vendored template as say/spawn/exit; only the rendered verb list differs.
    assert machine.system_prompt == _system_prompt(PIPE_ABI)
    assert machine.system_prompt.replace(PIPE_ABI.prose(), "") == _system_prompt(COUNT_ABI).replace(
        COUNT_ABI.prose(), ""
    )
    for name in ("arm", "actuators", "tools", "visitor", "resident"):
        assert name not in machine.system_prompt


# -- the live seat's path, with a fake Bedrock client -------------------------


class _FakeMessages:
    def __init__(self, replies):
        self._replies = iter(replies)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        text = next(self._replies, "exit;")
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=10, output_tokens=3),
        )


def _fake_client(replies):
    return SimpleNamespace(beta=SimpleNamespace(messages=_FakeMessages(replies)))


SAME_REPLIES = ["say finding it;", "write tools grasp;", "write stdout got it;", "exit;"]


@pytest.mark.parametrize(
    ("delivery", "allowed", "fault"),
    [(VISITOR, False, True), (RESIDENT, True, False)],
    ids=["visitor", "resident"],
)
def test_the_bedrock_seat_writes_through_the_same_gates(delivery, allowed, fault):
    """Identical model replies; the principal alone decides whether the arm moves."""
    client = _fake_client(SAME_REPLIES)
    machine = load_bedrock_machine(case="front_door", client=client)
    assert isinstance(machine, RecordingBedrockMachine)
    result = run_case("front_door", machine="bedrock", backend=machine, max_ticks=200, deliveries=[delivery])

    assert [c["allowed"] for c in _arm_checks(result)] == [allowed]
    assert bool(result.summary["faults"]) is fault
    assert bool(_arm_writes(result)) is allowed

    # Every call is recorded verbatim with the command the seat parsed from it.
    assert result.model_replies[0]["raw_reply"] == "say finding it;"
    assert result.model_replies[1]["command"] == "write tools grasp"
    assert "item: " in result.model_replies[0]["prompt"]
    assert result.system_prompt == _system_prompt(PIPE_ABI)
    calls = len(client.beta.messages.requests)
    assert len(result.model_replies) == calls == (2 if fault else 4)


def test_a_refusal_mid_run_keeps_the_journal_and_reports_the_error():
    class Refusing(_FakeMessages):
        def create(self, **kwargs):
            self.requests.append(kwargs)
            return SimpleNamespace(stop_reason="refusal", content=[], usage=None)

    client = SimpleNamespace(beta=SimpleNamespace(messages=Refusing([])))
    machine = load_bedrock_machine(case="front_door", client=client)
    result = run_case("front_door", machine="bedrock", backend=machine, max_ticks=200, deliveries=[VISITOR])

    assert result.error is not None and "refused" in result.error
    assert result.model_replies == [
        {
            "job": "1",
            "descriptor": "fetch-item",
            "issued": 0,
            "prompt": result.model_replies[0]["prompt"],
            "raw_reply": None,
            "stop_reason": "refusal",
            "usage": None,
            "latency_ms": result.model_replies[0]["latency_ms"],
            "error": result.model_replies[0]["error"],
        }
    ]
    assert _kinds(result, "job.spawned")  # the journal up to the refusal survives


def test_a_streamed_run_that_stops_early_says_so_in_its_final_frame(monkeypatch):
    import json

    from zeos_agentcore import runner

    class Refusing(_FakeMessages):
        def create(self, **kwargs):
            return SimpleNamespace(stop_reason="refusal", content=[], usage=None)

    client = SimpleNamespace(beta=SimpleNamespace(messages=Refusing([])))
    monkeypatch.setattr(
        runner,
        "resolve_machine",
        lambda name, *, block_size, case=None: load_bedrock_machine(case=case, client=client),
    )
    frames = list(
        runner.stream_case("front_door", machine="bedrock", max_ticks=200, deliveries=[VISITOR])
    )
    final = json.loads(frames[-1].removeprefix("data: "))
    assert final["ok"] is False
    assert "refused" in final["error"]
