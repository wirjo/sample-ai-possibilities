from __future__ import annotations

from types import SimpleNamespace

from zeos_warehouse import runtime_app


def test_runtime_runs_the_scripted_mission_offline():
    response = runtime_app.handle({"gateway": "offline"}, "session-runtime-app-test-0000-abcdef")
    assert response["ok"]
    assert response["session_id"] == "session-runtime-app-test-0000-abcdef"
    assert response["summary"]["capability_faults"][0]["pipe"] == "door"


def test_runtime_entrypoint_passes_the_session_id():
    response = runtime_app.invoke({"gateway": "offline", "variant": "misgranted"}, SimpleNamespace(session_id="s-1"))
    assert response["session_id"] == "s-1"
    assert response["summary"]["gateway_denials"][0]["denied_by"] == "no_door_open_from_missions"


def test_runtime_rejects_bad_input(monkeypatch):
    assert not runtime_app.handle({"machine": "nope"}, None)["ok"]
    assert not runtime_app.handle({"variant": "nope"}, None)["ok"]
    assert not runtime_app.handle({"gateway": "nope"}, None)["ok"]
    monkeypatch.delenv("ZEOS_GATEWAY_URL", raising=False)
    monkeypatch.setattr(runtime_app.config, "OUTPUTS_FILE", runtime_app.config.EXPERIMENT_DIR / "missing.json")
    assert "ZEOS_GATEWAY_URL" in runtime_app.handle({"gateway": "live"}, None)["error"]


def test_runtime_entrypoint_gives_the_same_journal_as_a_direct_run():
    from zeos_warehouse.mission import run_mission

    assert runtime_app.handle({"gateway": "offline"}, "s")["journal"] == run_mission().journal
