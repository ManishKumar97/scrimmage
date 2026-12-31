"""Gives each run a trace id, so that its lines can be found in the customer's own logs.

A traceparent is the standard text for it, such as 00-<trace id>-<span id>-01.
"""

import secrets


def create_traceparent() -> str:
    return f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


def get_trace_id(traceparent: str) -> str:
    return traceparent.split("-")[1]


def join_trace(traceparent: str) -> None:
    """Make the spans and logs of this process a part of the trace.

    Only for a customer who uses OpenTelemetry. It does not read TRACEPARENT by itself.
    """
    try:
        from opentelemetry import context, trace
    except ImportError:
        return
    _, trace_id, span_id, flags = traceparent.split("-")
    parent = trace.SpanContext(
        int(trace_id, 16),
        int(span_id, 16),
        is_remote=True,
        trace_flags=trace.TraceFlags(int(flags)),
    )
    context.attach(trace.set_span_in_context(trace.NonRecordingSpan(parent)))
