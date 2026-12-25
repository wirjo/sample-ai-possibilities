"""How the terminal output labels each intake and actuation outcome."""

from __future__ import annotations

from zeos_warehouse.cli import actuation_verdict, intake_verdict


def item(**kw):
    return {"allowed": False, "denied_by": None, "detail": "x", **kw}


def test_intake_verdicts_tell_a_guardrail_catch_from_other_refusals():
    assert intake_verdict(item(allowed=True)) == "accepted"
    assert intake_verdict(item(denied_by="work_order_prompt_attack")).startswith("FLAGGED")
    assert intake_verdict(item(denied_by="policy-evaluation-error")).startswith("REFUSED")
    assert intake_verdict(item(sent=False)).startswith("REJECTED before the Gateway")
    assert intake_verdict(item()).startswith("NOT SCREENED")


def test_actuation_verdicts():
    assert actuation_verdict(item(allowed=True)) == "allowed"
    assert actuation_verdict(item(sent=False)).startswith("NOT SENT")
    assert actuation_verdict(item(denied_by="drive_speed_cap")) == "DENIED by drive_speed_cap"
    assert actuation_verdict(item(unconfirmed=True)).startswith("UNCONFIRMED")
    assert actuation_verdict(item()).startswith("FAILED")
