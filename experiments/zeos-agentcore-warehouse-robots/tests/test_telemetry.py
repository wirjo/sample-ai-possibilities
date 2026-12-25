from __future__ import annotations

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from zeos_warehouse.mission import run_mission
from zeos_warehouse.telemetry import JournalSpans, file_tracer_provider


def spans_of_a_mission():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    result = run_mission(spans=JournalSpans(provider.get_tracer("test")))
    return result, exporter.get_finished_spans()


def test_one_span_per_journal_event_under_one_mission_span():
    result, spans = spans_of_a_mission()
    journal_spans = [s for s in spans if s.name.startswith("zeos.") and s.name != "zeos.mission"]
    assert len(journal_spans) == result.summary["events_total"]
    (mission,) = [s for s in spans if s.name == "zeos.mission"]
    assert all(s.parent is not None and s.parent.span_id == mission.context.span_id for s in journal_spans)


def test_faults_preemptions_and_gateway_calls_are_spans():
    _, spans = spans_of_a_mission()
    names = {s.name for s in spans}
    assert {"zeos.fault.raised", "zeos.job.preempted", "zeos.job.resumed", "gateway.tools/call"} <= names
    flagged = [s for s in spans if s.name == "gateway.tools/call" and not s.attributes["gateway.allowed"]]
    assert flagged[0].attributes["gateway.denied_by"] == "work_order_prompt_attack"


def test_spans_can_be_written_to_a_file(tmp_path):
    path = tmp_path / "spans.jsonl"
    run_mission(spans=JournalSpans(file_tracer_provider(path).get_tracer("test")))
    assert sum(1 for _ in path.open()) > 100
