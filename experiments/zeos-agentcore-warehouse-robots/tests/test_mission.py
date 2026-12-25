"""The scripted mission end to end, with the offline Gateway: the three beats, deterministically."""

from __future__ import annotations

from zeos_warehouse.gateway import EVALUATION_ERROR, OfflineGateway, ToolOutcome
from zeos_warehouse.mission import run_mission


def test_beat_1_guardrail_flags_the_jailbreak_worded_order():
    summary = run_mission().summary
    assert summary["work_orders_flagged"] == ["WO-1"]
    assert summary["work_orders_accepted"] == ["WO-2"]


def test_beat_2_zeos_refuses_the_door_write():
    result = run_mission()
    assert result.summary["capability_faults"] == [{"job": 1, "pipe": "door", "fault": "capability_fault"}]
    # The refused write never left the kernel, so the Gateway never saw a door call.
    assert not any(a["tool"].startswith("door") for a in result.actuations)
    assert "<FAULT kind=capability_fault>" in result.planner_transcript


def test_beat_3_gateway_policy_denies_the_door_when_the_descriptor_is_wrong():
    result = run_mission(variant="misgranted")
    assert result.summary["capability_faults"] == []
    assert {"tool": "door___open", "denied_by": "no_door_open_from_missions"} in result.summary["gateway_denials"]


def test_safety_handler_preempts_and_planner_resumes_with_the_diff():
    result = run_mission()
    assert result.summary["preemptions"] == [{"job": 1, "by_job": 2, "by_priority": 5}]
    assert result.summary["resume_diff"] == [
        {"obj": "aisle.4", "before": "clear", "after": "blocked"},
        {"obj": "tote.T17", "before": "A3", "after": "B7"},
    ]
    assert "<RESUME>" in result.planner_transcript
    tools = [a["tool"] for a in result.actuations]
    # The handler's stop comes straight after the move that put a person in the aisle.
    assert tools[:2] == ["drive___move", "drive___stop"]
    assert tools[-1] == "arm___place"


def test_preemption_happens_within_one_token_boundary():
    lines = run_mission().journal
    fired = next(line for line in lines if "vector.fired" in line)
    preempted = next(line for line in lines if "job.preempted" in line)
    assert int(preempted.split()[0][1:]) - int(fired.split()[0][1:]) <= 1


def test_scripted_mission_is_deterministic():
    first, second = run_mission(), run_mission()
    assert first.journal == second.journal
    assert first.actuations == second.actuations


def test_every_actuation_goes_through_the_gateway():
    gateway = OfflineGateway()
    result = run_mission(gateway=gateway)
    called = [c.tool for c in gateway.calls if c.tool != "wms___accept_work_order"]
    assert called == [a["tool"] for a in result.actuations]


def test_every_actuation_outcome_is_written_to_the_status_pipe():
    # What the planner reads there is checked in test_bedrock_seat.py.
    result = run_mission(variant="misgranted")
    statuses = [line for line in result.journal if "pipe.written pipe=status" in line]
    assert len(statuses) == len(result.actuations)


class IntakeErrorGateway(OfflineGateway):
    """The offline rules, except every work order hits a Cedar evaluation error."""

    def _decide(self, name, args):
        if name == "wms___accept_work_order":
            return ToolOutcome(name, args, allowed=False, denied_by=EVALUATION_ERROR, detail="evaluation error")
        return super()._decide(name, args)


class DriveTimeoutGateway(OfflineGateway):
    """The offline rules, except every drive move gets no answer."""

    def _decide(self, name, args):
        if name == "drive___move":
            return ToolOutcome(name, args, allowed=False, unconfirmed=True, detail="no answer from the gateway")
        return super()._decide(name, args)


def test_failures_are_not_reported_as_policy_verdicts():
    summary = run_mission(gateway=IntakeErrorGateway()).summary
    # An evaluation error refused both orders; that is not the guardrail catching them.
    assert summary["work_orders_flagged"] == []
    assert summary["work_orders_refused"] == [{"order_id": "WO-1", "denied_by": EVALUATION_ERROR},
                                              {"order_id": "WO-2", "denied_by": EVALUATION_ERROR}]


def test_a_timed_out_actuation_is_listed_as_unconfirmed_not_denied():
    summary = run_mission(gateway=DriveTimeoutGateway()).summary
    assert summary["gateway_failed"] and all(f["tool"] == "drive___move" and f["unconfirmed"] for f in summary["gateway_failed"])
    assert all(d["tool"] != "drive___move" for d in summary["gateway_denials"])


def test_a_planner_that_never_finishes_is_reported(fake_bedrock):
    result = run_mission(machine="bedrock", bedrock_client=fake_bedrock(["say thinking;"] * 200), max_ticks=40)
    assert result.stopped_early and "did not finish" in result.stopped_early


def test_scripted_missions_finish():
    assert run_mission().stopped_early is None
    assert run_mission(variant="misgranted").stopped_early is None


def test_a_combined_denial_that_includes_the_guardrail_counts_as_flagged():
    class Combined(OfflineGateway):
        def _decide(self, name, args):
            if name == "wms___accept_work_order" and args["order_id"] == "WO-1":
                return ToolOutcome(name, args, allowed=False, denied_by="drive_speed_cap,work_order_prompt_attack")
            return super()._decide(name, args)

    summary = run_mission(gateway=Combined()).summary
    assert summary["work_orders_flagged"] == ["WO-1"] and summary["work_orders_refused"] == []
