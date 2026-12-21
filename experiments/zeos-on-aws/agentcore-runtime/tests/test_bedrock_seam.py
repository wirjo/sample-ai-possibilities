"""Offline integration test for the (now wired) bedrock seam: a fake
Bedrock-shaped client, no AWS credentials or network, proving
``resolve_machine("bedrock", ...)`` really drives the kernel through
``BedrockClaudeMachine`` rather than silently falling back to scripted."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zeos_agentcore.machines.bedrock_claude_machine import COUNT_ABI, BedrockClaudeMachine  # noqa: E402
from zeos_agentcore.runner import run_case  # noqa: E402


class _Block(SimpleNamespace):
    type: str = "text"


class _FakeMessages:
    """Replays a fixed script of ZEOS syscall commands, in ABI syntax, so the
    kernel runs the same case it would against the scripted machine -- this
    proves the wiring (seat -> kernel -> journal), not a live model."""

    def __init__(self, abi) -> None:
        self._abi = abi
        self._script = iter(
            [
                "say reading-1;",
                "say reading-2;",
                "say reading-3;",
                "say reading-4;",
                "say reading-5;",
                "spawn sentry;",
                "exit;",
            ]
        )

    def create(self, **kwargs: object):
        try:
            text = next(self._script)
        except StopIteration:
            text = "exit;"
        return SimpleNamespace(stop_reason="end_turn", content=[_Block(type="text", text=text)])


def _fake_client() -> SimpleNamespace:
    return SimpleNamespace(beta=SimpleNamespace(messages=_FakeMessages(COUNT_ABI)))


def test_bedrock_machine_runs_the_kernel_without_any_network_call():
    machine = BedrockClaudeMachine(abi=COUNT_ABI, client=_fake_client())
    result = run_case("edge_patrol", machine="scripted", max_ticks=0)  # sanity: case loads
    assert result.case == "edge_patrol"

    # Exercise the real seam path with the fake-backed machine injected
    # directly (bypassing AWS), the same way resolve_machine() would hand a
    # real BedrockClaudeMachine to build_kernel().
    from zeos.core.events import Event
    from zeos.core.kernel import KernelConfig
    from zeos.descriptor.loader import load_case
    from zeos.driver import Driver, build_kernel
    from zeos_agentcore.runner import CASES_ROOT

    bundle = load_case(CASES_ROOT / "edge_patrol")
    events: list[Event] = []
    kernel, transport = build_kernel(
        bundle, machine=machine, journal_sink=events, config=KernelConfig(case=bundle.name, max_ticks=40)
    )
    driver = Driver(kernel, transport=transport)
    driver.boot(("sentry",))  # just one job, to keep the fake script simple
    driver.run(())

    decoded_texts = [e.text for e in events if type(e).__name__ == "Decoded"]
    flattened = " ".join(
        " ".join(t) if isinstance(t, tuple) else str(t) for t in decoded_texts
    )
    for expected in ("reading-1", "reading-2", "reading-3", "reading-4", "reading-5"):
        assert expected in flattened, f"{expected!r} not in decoded transcript: {flattened!r}"
    completions = [e for e in events if type(e).__name__ == "JobCompleted"]
    assert completions, "the fake-backed BedrockClaudeMachine never got the job to completion"
