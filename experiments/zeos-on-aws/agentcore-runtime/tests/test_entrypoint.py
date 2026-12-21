"""Local smoke test: run the entrypoint the same way AgentCore Runtime will
call it, without needing AWS at all. This is the test we run before every
deploy."""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zeos_agentcore.main import invoke  # noqa: E402
from zeos_agentcore.runner import list_cases, run_case  # noqa: E402


def test_scripted_run_is_deterministic():
    first = run_case("edge_patrol", machine="scripted", max_ticks=32)
    second = run_case("edge_patrol", machine="scripted", max_ticks=32)
    assert first.lines == second.lines
    assert first.ticks == second.ticks == 32


def test_scripted_run_boots_both_jobs():
    result = run_case("edge_patrol", machine="scripted", max_ticks=32)
    assert result.summary["boot"] == ["sentry", "courier"]
    assert any("text=reading-1" in line for line in result.lines)
    assert any("text=relay-1" in line for line in result.lines)


def test_invoke_entrypoint_returns_journal_and_summary():
    response = invoke({"case": "edge_patrol", "machine": "scripted", "max_ticks": 32})
    assert response["ok"] is True
    assert response["case"] == "edge_patrol"
    assert response["ticks"] == 32
    assert len(response["journal"]) == response["summary"]["events_total"]


def test_invoke_unknown_case_is_a_clean_error_not_a_crash():
    response = invoke({"case": "does-not-exist"})
    assert response["ok"] is False
    assert "edge_patrol" in response["available_cases"]


def test_bedrock_machine_resolves_without_any_network_call():
    # machine="bedrock" is wired (tests/test_bedrock_seam.py proves it drives
    # the kernel correctly with a mocked client). This test only checks that
    # resolving it constructs a real BedrockClaudeMachine -- it deliberately
    # stops short of running the kernel, which would call the real Bedrock
    # API and cost real time/money/credentials every test run.
    from zeos_agentcore.machines.bedrock_claude_machine import BedrockClaudeMachine
    from zeos_agentcore.runner import resolve_machine

    machine = resolve_machine("bedrock", block_size=16)
    assert isinstance(machine, BedrockClaudeMachine)


def test_invoke_unknown_machine_is_a_clean_error_not_a_crash():
    response = invoke({"case": "edge_patrol", "machine": "not-a-real-machine"})
    assert response["ok"] is False


def test_invoke_streaming_yields_one_frame_per_event_plus_summary():
    frames = list(invoke({"case": "edge_patrol", "machine": "scripted", "max_ticks": 32, "stream": True}))
    non_stream = run_case("edge_patrol", machine="scripted", max_ticks=32)
    assert len(frames) == len(non_stream.lines) + 1  # + the trailing summary frame
    assert frames[0].startswith("data: ")
    assert "summary" in frames[-1]


def test_edge_patrol_case_is_bundled():
    assert "edge_patrol" in list_cases()
