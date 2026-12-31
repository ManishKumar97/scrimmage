"""Shows one saved run, step by step."""

from scrimmage import spans
from scrimmage.records import SavedRun, read_message
from scrimmage.spans import Span, ToolKind, format_call, format_time, read_tool_call


def choose_run(runs: list[SavedRun], number: int | None) -> SavedRun | None:
    """Return the run with this number. Without one, the first that failed, or the first."""
    if number is None:
        return next((run for run in runs if run.span.error is not None), runs[0])
    return next((run for run in runs if run.span.attributes[spans.RUN_NUMBER] == number), None)


def format_run(run: SavedRun) -> str:
    """Return the whole run as text."""
    attributes = run.span.attributes
    result = "PASS" if run.span.error is None else "FAIL"
    lines = [
        f"{result} {attributes[spans.TEST_NAME]} run {attributes[spans.RUN_NUMBER]}",
        f"started   {format_time(run.span.start_ns)}",
        f"duration  {format_duration(run.span)}",
        f"trace     {run.span.trace_id}",
    ]
    if spans.INPUT in attributes:
        lines.append(f"input     {read_message(attributes[spans.INPUT])}")
    lines.append("")
    if run.steps:
        lines += [*(format_step(step) for step in run.steps), ""]
    if spans.OUTPUT in attributes:
        lines.append(f"answer    {read_message(attributes[spans.OUTPUT])}")
    else:
        lines.append("answer    None")
    lines += [f"failure   {failure}" for failure in attributes.get(spans.FAILURES, [])]
    if run.log_file:
        lines.append(f"log       {run.log_file}")
    return "\n".join(lines)


def format_step(step: Span) -> str:
    """Return one call to a tool or a model as a line."""
    details: list[str] = []
    if spans.TOOL_NAME in step.attributes:
        call = read_tool_call(step)
        name, outcome = format_call(call.tool, call.args), f"returned {call.result!r}"
        if call.kind is not ToolKind.REAL:
            details.append(call.kind)
    else:
        name, outcome = f"model {step.attributes[spans.MODEL]}", "answered"
        if spans.INPUT_TOKENS in step.attributes:
            tokens_out = step.attributes.get(spans.OUTPUT_TOKENS, 0)
            details.append(f"{step.attributes[spans.INPUT_TOKENS]} tokens in, {tokens_out} out")
    if step.error == spans.NEVER_ENDED:
        outcome = step.error
    elif step.error is not None:
        outcome = f"raised {step.error}"
    details.append(format_duration(step))
    time = format_time(step.start_ns).split("T")[1]  # the day is in the line started
    return f"{time}  {name} {outcome} ({', '.join(details)})"


def format_duration(span: Span) -> str:
    return f"{((span.end_ns or span.start_ns) - span.start_ns) / 1_000_000_000:.3f}s"
