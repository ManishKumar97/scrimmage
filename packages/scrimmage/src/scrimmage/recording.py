"""Records the steps of an agent with OpenTelemetry, inside the agent's own process."""

import json
import os
import threading
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer

from scrimmage import spans
from scrimmage.spans import ToolKind


class Recording(SpanProcessor):
    """The spans of one run. Outside the agent, nothing is recorded and all tools are the real ones.

    OpenTelemetry calls on_start and on_end for each span. Both save it, so a run that is stopped
    still shows its steps, also the one that never ended.
    """

    def __init__(self, spans_file: Path, traceparent: str) -> None:
        self.spans_file = spans_file
        self.agent_is_running = False
        self.lock = threading.Lock()  # an agent can call tools from several threads
        self.run_context = create_run_context(traceparent)
        self.tracer = create_tracer(self)

    def start_tool_call(
        self, tool: str, kind: ToolKind, args: dict[str, Any]
    ) -> AbstractContextManager[trace.Span]:
        attributes = {
            spans.OPERATION: "execute_tool",
            spans.TOOL_NAME: tool,
            spans.TOOL_KIND: kind.value,
            spans.TOOL_ARGUMENTS: json.dumps(args, ensure_ascii=False),
        }
        return self.start_span(f"execute_tool {tool}", SpanKind.INTERNAL, attributes)

    def start_model_call(self, model: str) -> AbstractContextManager[trace.Span]:
        attributes = {
            spans.OPERATION: "chat",
            spans.PROVIDER: "openai",
            spans.MODEL: model,
        }
        return self.start_span(f"chat {model}", SpanKind.CLIENT, attributes)

    def start_span(
        self, name: str, kind: SpanKind, attributes: dict[str, str]
    ) -> AbstractContextManager[trace.Span]:
        # A thread that the agent started has no current span. Then the run is the parent.
        has_parent = trace.get_current_span().get_span_context().is_valid
        return self.tracer.start_as_current_span(
            name,
            context=None if has_parent else self.run_context,
            kind=kind,
            attributes=attributes,
            record_exception=False,  # set_error does both
            set_status_on_exception=False,
        )

    def on_start(self, span: ReadableSpan, parent_context: Context | None = None) -> None:
        self.save(span)

    def on_end(self, span: ReadableSpan) -> None:
        self.save(span)

    def save(self, span: ReadableSpan) -> None:
        line = json.dumps(spans.to_otlp(convert_span(span)))
        with self.lock, self.spans_file.open("a", encoding="utf-8") as file:
            file.write(line + "\n")


def create_run_context(traceparent: str) -> Context:
    """Return a context with the span of the run, which Scrimmage itself writes at the end."""
    _, trace_id, span_id, flags = traceparent.split("-")
    run = trace.SpanContext(
        int(trace_id, 16),
        int(span_id, 16),
        is_remote=True,
        trace_flags=trace.TraceFlags(int(flags)),
    )
    return trace.set_span_in_context(trace.NonRecordingSpan(run))


def create_tracer(processor: SpanProcessor) -> Tracer:
    """Create a tracer that is separate from the one of the customer."""
    # Settings such as OTEL_SDK_DISABLED are for the customer's own spans, not for ours.
    settings = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("OTEL_")}
    try:
        provider = TracerProvider(sampler=ALWAYS_ON, resource=Resource({}), shutdown_on_exit=False)
        provider.add_span_processor(processor)
        return provider.get_tracer("scrimmage")
    finally:
        os.environ.update(settings)


def set_error(span: trace.Span, error_type: str, message: str) -> None:
    span.set_attribute(spans.ERROR_TYPE, error_type)
    span.set_status(Status(StatusCode.ERROR, message))


def set_exception(span: trace.Span, exc: BaseException) -> None:
    set_error(span, type(exc).__name__, f"{type(exc).__name__}: {exc}")


def convert_span(span: ReadableSpan) -> spans.Span:
    """Copy a span of OpenTelemetry into one that we can write to a file."""
    context = span.get_span_context() or trace.INVALID_SPAN_CONTEXT
    is_error = span.status.status_code is StatusCode.ERROR
    return spans.Span(
        name=span.name,
        trace_id=trace.format_trace_id(context.trace_id),
        span_id=trace.format_span_id(context.span_id),
        parent_id=trace.format_span_id(span.parent.span_id) if span.parent else None,
        start_ns=span.start_time or 0,
        end_ns=span.end_time,
        attributes=dict(span.attributes or {}),
        error=(span.status.description or "error") if is_error else None,
        is_request=span.kind is SpanKind.CLIENT,
    )
