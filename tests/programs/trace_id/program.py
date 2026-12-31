"""Returns the trace id that its logs would show, as a customer with OpenTelemetry sees it."""

import os

import tools
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

trace.set_tracer_provider(TracerProvider())  # the setup of the customer


async def answer() -> dict[str, str]:
    with trace.get_tracer("shop").start_as_current_span("answer") as span:
        tools.get_order()
        return {
            "span": trace.format_trace_id(span.get_span_context().trace_id),
            "span_id": trace.format_span_id(span.get_span_context().span_id),
            "environment": os.environ["TRACEPARENT"].split("-")[1],
        }
