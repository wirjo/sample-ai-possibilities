"""AgentCore Observability: one OpenTelemetry span per ZEOS journal event.

The kernel calls ``on_event`` for every event it journals (``build_kernel(on_event=...)``),
and each becomes a span named ``zeos.<kind>`` under one ``zeos.mission`` span. Gateway tool
calls get their own ``gateway.tools/call`` spans. In AgentCore Runtime the AWS Distro for
OpenTelemetry (``opentelemetry-instrument`` in the container) exports these to CloudWatch,
where preemptions, faults and resumes read as one trace per mission. ``traced`` wraps the
Gateway client so that each tool call is a span covering the call itself.

Only the OpenTelemetry *API* is used here. With no SDK configured the spans are no-ops, so
a local run costs nothing; ``JsonLinesExporter`` writes them to a file instead.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from opentelemetry import trace
from zeos.core.events import Event
from zeos.monitor.state import render_event

from zeos_warehouse.gateway import Gateway, ToolOutcome

__all__ = ["JournalSpans", "TracedGateway", "JsonLinesExporter", "file_tracer_provider"]

TRACER_NAME = "zeos_warehouse"


class JournalSpans:
    """Turns journal events and Gateway outcomes into spans."""

    def __init__(self, tracer: trace.Tracer | None = None) -> None:
        self._tracer = tracer or trace.get_tracer(TRACER_NAME)

    @contextmanager
    def mission(self, **attributes: Any) -> Iterator[trace.Span]:
        with self._tracer.start_as_current_span("zeos.mission", attributes=_clean(attributes)) as span:
            yield span

    def on_event(self, event: Event) -> None:
        attributes: dict[str, Any] = {
            "zeos.kind": type(event).KIND,
            "zeos.virtual_ns": event.clock.virtual_ns,
            "zeos.line": render_event(event),
        }
        job = getattr(event, "job", None)
        if job is not None:
            attributes["zeos.job"] = int(job)
        fault = getattr(event, "fault", None)
        if fault is not None:
            attributes["zeos.fault"] = str(fault)
        with self._tracer.start_as_current_span(f"zeos.{type(event).KIND}", attributes=attributes):
            pass

    def traced(self, gateway: Gateway, now_ms: Callable[[], int]) -> TracedGateway:
        return TracedGateway(gateway, self._tracer, now_ms)


class TracedGateway:
    """A Gateway client whose every ``call_tool`` is a ``gateway.tools/call`` span."""

    def __init__(self, gateway: Gateway, tracer: trace.Tracer, now_ms: Callable[[], int]) -> None:
        self._gateway = gateway
        self._tracer = tracer
        self._now_ms = now_ms

    def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        attributes = {"gateway.tool": name, "zeos.virtual_ms": self._now_ms()}
        with self._tracer.start_as_current_span("gateway.tools/call", attributes=attributes) as span:
            outcome = self._gateway.call_tool(name, args)
            span.set_attribute("gateway.allowed", outcome.allowed)
            span.set_attribute("gateway.denied_by", outcome.denied_by or "")
            span.set_attribute("gateway.unconfirmed", outcome.unconfirmed)
            if not outcome.allowed:
                reason = outcome.denied_by or ("unconfirmed" if outcome.unconfirmed else "refused")
                span.set_status(trace.Status(trace.StatusCode.ERROR, reason))
        return outcome


def _clean(attributes: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in attributes.items() if v is not None}


class JsonLinesExporter:
    """A minimal OpenTelemetry ``SpanExporter`` that appends finished spans to a file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.write_text("", encoding="utf-8")

    def export(self, spans: Sequence[Any]) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        with self.path.open("a", encoding="utf-8") as handle:
            for span in spans:
                handle.write(
                    json.dumps(
                        {
                            "name": span.name,
                            "trace_id": format(span.context.trace_id, "032x"),
                            "span_id": format(span.context.span_id, "016x"),
                            "parent_id": format(span.parent.span_id, "016x") if span.parent else None,
                            "attributes": dict(span.attributes or {}),
                        }
                    )
                    + "\n"
                )
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def file_tracer_provider(path: Path) -> Any:
    """A tracer provider that writes every span to ``path`` as JSON lines (needs opentelemetry-sdk)."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(JsonLinesExporter(path)))
    return provider
