"""Shows one saved run, step by step."""

from typing import Any

from scrimmage.tool_calls import format_call


def choose_run(records: list[dict[str, Any]], number: int | None) -> dict[str, Any] | None:
    """Return the run with this number. Without one, the first that failed, or the first."""
    if number is None:
        return next((record for record in records if not record["passed"]), records[0])
    return next((record for record in records if record["run"] == number), None)


def format_run(record: dict[str, Any]) -> str:
    """Return the whole run as text."""
    lines = [
        f"{'PASS' if record['passed'] else 'FAIL'} {record['test']} run {record['run']}",
        f"started   {record['started_at']}",
        f"duration  {record['duration_seconds']}s",
        f"trace     {record['trace_id']}",
        f"input     {format_value(record['input'])}",
        "",
    ]
    if record["calls"]:
        lines += [*(format_step(call) for call in record["calls"]), ""]
    lines.append(f"answer    {format_value(record['answer'])}")
    lines += [f"failure   {failure}" for failure in record["failures"]]
    if record["log"]:
        lines.append(f"log       {record['log']}")
    return "\n".join(lines)


def format_step(call: dict[str, Any]) -> str:
    """Return one tool call as a line."""
    duration = call["duration_seconds"]
    details = [] if call["kind"] == "real" else [call["kind"]]
    if duration is None:
        outcome = "never ended"
    else:
        outcome = f"raised {call['error']}" if call["error"] else f"returned {call['result']!r}"
        details.append(f"{duration}s")
    time = call["started_at"].split("T")[1]  # the day is in the line started
    text = f"{time}  {format_call(call['tool'], call['args'])} {outcome}"
    return f"{text} ({', '.join(details)})" if details else text


def format_value(value: Any) -> str:
    """Return a text as it is, and anything else as Python shows it."""
    return value if isinstance(value, str) else repr(value)
