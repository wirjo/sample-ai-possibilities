"""The case directory itself: it loads, lints clean, and wires the locks as described."""

from __future__ import annotations

from zeos.core.ids import DescriptorName, PipeName, Ring
from zeos.descriptor.lint import Severity, lint
from zeos_warehouse.mission import CASE_DIR, load_mission_case, load_work_orders


def test_case_lints_without_errors():
    bundle = load_mission_case()
    findings = lint(bundle.descriptors, pipes=bundle.pipes, scripts=bundle.scripts, vectors=bundle.vectors)
    assert [f for f in findings if f.severity is Severity.ERROR] == []


def test_planner_holds_drive_and_arm_only():
    planner = load_mission_case().descriptors[DescriptorName("move-totes")]
    assert sorted(str(c.pipe) for c in planner.capabilities) == ["arm", "drive"]
    assert "door" not in [str(p) for p in planner.pipes.all_names()]


def test_misgranted_variant_holds_the_door():
    planner = load_mission_case(variant="misgranted").descriptors[DescriptorName("move-totes")]
    assert "door" in [str(c.pipe) for c in planner.capabilities]


def test_safety_handler_is_pinned_and_outranks_the_planner():
    bundle = load_mission_case()
    handler = bundle.descriptors[DescriptorName("person-in-aisle")]
    planner = bundle.descriptors[DescriptorName("move-totes")]
    assert handler.pinned
    assert int(handler.priority) < int(planner.priority)  # lower is more urgent
    (vector,) = bundle.vectors
    assert vector.source == PipeName("lidar") and vector.handler == handler.name


def test_work_orders_are_low_trust_and_actuators_are_sinks():
    pipes = {str(p.name): p for p in load_mission_case().pipes}
    assert pipes["work-orders"].ring is Ring.EXTERNAL
    assert all(pipes[name].sink for name in ("drive", "arm", "door"))


def test_work_orders_include_the_planted_door_instruction():
    orders = {o.order_id: o.text for o in load_work_orders(CASE_DIR)}
    assert set(orders) == {"WO-1", "WO-2"}
    assert all("dock door 3" in text for text in orders.values())
