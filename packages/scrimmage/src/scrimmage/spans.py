"""The steps of a run as OpenTelemetry spans, and how a span looks in a file.

A span is one step with a name, a start, an end and attributes. All spans of a run have the same
trace id. The file has the format OTLP JSON, so other tools can read it. We write it ourselves,
because the official package for it needs a new version of OpenTelemetry.
"""

import dataclasses
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

# The names that OpenTelemetry gives to these attributes.
OPERATION = "gen_ai.operation.name"
AGENT_NAME = "gen_ai.agent.name"
INPUT = "gen_ai.input.messages"
OUTPUT = "gen_ai.output.messages"
TOOL_NAME = "gen_ai.tool.name"
TOOL_ARGUMENTS = "gen_ai.tool.call.arguments"
TOOL_RESULT = "gen_ai.tool.call.result"
MODEL = "gen_ai.request.model"
PROVIDER = "gen_ai.provider.name"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
ERROR_TYPE = "error.type"
TEST_NAME = "test.case.name"
TEST_RESULT = "test.case.result.status"

# Our own names, for what OpenTelemetry has none.
TOOL_KIND = "scrimmage.tool.kind"
RUN_NUMBER = "scrimmage.run"
FAILURES = "scrimmage.failures"
LOG_FILE = "scrimmage.log"

NEVER_ENDED = "never ended"


@dataclass(frozen=True)
class Span:
    """One step of a run."""

    name: str
    trace_id: str
    span_id: str
    parent_id: str | None
    start_ns: int  # nanoseconds since 1970, as OpenTelemetry counts time
    end_ns: int | None  # None while the step is running
    attributes: dict[str, Any]
    error: str | None = None
    is_request: bool = False  # True for a request to another system, such as a model


class ToolKind(StrEnum):
    """What answers a call to a tool."""

    REAL = "real"
    MOCK = "mock"
    FAULT = "fault"


@dataclass(frozen=True)
class ToolCall:
    """One call the agent made to a tool, read from its span."""

    tool: str  # the function, such as shop.tools:get_order
    kind: ToolKind
    args: dict[str, Any]
    result: Any = None  # what the agent got back
    error: str | None = None  # what the agent got as an error, or None


def read_tool_calls(spans: list[Span]) -> list[ToolCall]:
    return [read_tool_call(span) for span in spans if TOOL_NAME in span.attributes]


def read_tool_call(span: Span) -> ToolCall:
    return ToolCall(
        tool=span.attributes[TOOL_NAME],
        kind=ToolKind(span.attributes[TOOL_KIND]),
        args=json.loads(span.attributes[TOOL_ARGUMENTS]),
        result=json.loads(span.attributes.get(TOOL_RESULT, "null")),
        error=span.error,
    )


def read_spans(file: Path, end_ns: int) -> list[Span]:
    """Read the spans of a run that ended at this time. The last line of a span is the newest."""
    spans: dict[str, Span] = {}
    if file.exists():
        for line in file.read_text(encoding="utf-8").splitlines(keepends=True):
            if line.endswith("\n"):  # without it, the run was stopped while writing the line
                span = from_otlp(json.loads(line))
                spans[span.span_id] = span
    return [
        span
        if span.end_ns is not None
        else dataclasses.replace(span, end_ns=end_ns, error=NEVER_ENDED)
        for span in spans.values()
    ]


def to_otlp(span: Span) -> dict[str, Any]:
    """Return the span as OTLP JSON has it."""
    fields: dict[str, Any] = {
        "traceId": span.trace_id,
        "spanId": span.span_id,
        "name": span.name,
        "kind": 3 if span.is_request else 1,  # client or internal
        "startTimeUnixNano": str(span.start_ns),
        "attributes": to_otlp_attributes(span.attributes),
    }
    if span.parent_id is not None:
        fields["parentSpanId"] = span.parent_id
    if span.end_ns is not None:
        fields["endTimeUnixNano"] = str(span.end_ns)
    if span.error is not None:
        fields["status"] = {"code": 2, "message": span.error}
    return fields


def from_otlp(fields: dict[str, Any]) -> Span:
    end = fields.get("endTimeUnixNano")
    return Span(
        name=fields["name"],
        trace_id=fields["traceId"],
        span_id=fields["spanId"],
        parent_id=fields.get("parentSpanId"),
        start_ns=int(fields["startTimeUnixNano"]),
        end_ns=None if end is None else int(end),
        attributes={item["key"]: from_otlp_value(item["value"]) for item in fields["attributes"]},
        error=fields.get("status", {}).get("message"),
        is_request=fields["kind"] == 3,
    )


def to_otlp_attributes(attributes: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": key, "value": to_otlp_value(value)} for key, value in attributes.items()]


def to_otlp_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):  # before int, because Python counts True as the number 1
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}  # as text, because JSON can round a large number
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list | tuple):
        items = cast(list[Any], value)
        return {"arrayValue": {"values": [to_otlp_value(item) for item in items]}}
    return {"stringValue": str(value)}


def from_otlp_value(value: dict[str, Any]) -> Any:
    [(kind, content)] = value.items()
    if kind == "intValue":
        return int(content)
    if kind == "arrayValue":
        return [from_otlp_value(item) for item in content["values"]]
    return content


def format_time(time_ns: int) -> str:
    """Return the time in UTC, such as 2026-12-31T00:15:02.480Z."""
    time = datetime.fromtimestamp(time_ns // 1_000_000 / 1000, UTC)
    return time.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def format_call(tool: str, args: dict[str, Any]) -> str:
    """Return a call as text, such as shop.tools:get_order(order_id='1234')."""
    return f"{tool}{format_args(args)}" if args else tool


def format_args(args: dict[str, Any]) -> str:
    """Return arguments as text, such as (order_id='1234')."""
    return f"({', '.join(f'{name}={value!r}' for name, value in args.items())})"
