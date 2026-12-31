"""Compares what a test expects with what happened in a run."""

from dataclasses import dataclass
from typing import Any

from scrimmage.compare import args_match, values_equal
from scrimmage.config import Expect, ExpectedCall
from scrimmage.runner import Run
from scrimmage.spans import ToolCall, format_args, format_call, read_tool_calls


@dataclass(frozen=True)
class Failure:
    """One thing that is not as the test expects, in words for the customer."""

    where: str  # the answer, or a function with its arguments
    expected: str
    actual: str


def find_failures(expect: Expect, run: Run) -> list[Failure]:
    """Return each thing that is not as expected. With none, the test passed."""
    failures = [
        *check_answer(expect.answer_contains, run.result),
        *check_calls(expect.calls, read_tool_calls(run.spans)),
    ]
    if expect.verify is not None:
        failures += check_verify(expect.verify, run)
    return failures


def check_answer(expected_texts: list[str], result: Any) -> list[Failure]:
    """Each text must be in the answer. An answer that is not a text is searched as one."""
    answer = "" if result is None else str(result)
    return [
        Failure("answer", repr(text), truncate(repr(result)))
        for text in expected_texts
        if text not in answer
    ]


def check_calls(expected_calls: list[ExpectedCall], calls: list[ToolCall]) -> list[Failure]:
    """Each expected call must be there as often as times says, or at least once without it."""
    failures: list[Failure] = []
    for expected in expected_calls:
        count = sum(is_expected(call, expected) for call in calls)
        is_met = count > 0 if expected.times is None else count == expected.times
        if not is_met:
            failures.append(describe_failure(expected, count, calls))
    return failures


def is_expected(call: ToolCall, expected: ExpectedCall) -> bool:
    """True if the call fits. A call that failed counts too, because the agent did make it."""
    return (
        call.tool == expected.tool
        and args_match(call.args, expected.args)
        and (expected.returns is None or values_equal(call.result, expected.returns))
    )


def describe_failure(expected: ExpectedCall, count: int, calls: list[ToolCall]) -> Failure:
    """Say what was wrong, which is the number of calls, the arguments or the returned value."""
    same_tool = [call for call in calls if call.tool == expected.tool]

    # The number of calls is wrong.
    if count > 0 or not same_tool:
        wanted = "a call" if expected.times is None else format_count(expected.times)
        actual = format_count(count)
        if expected.returns is not None:
            wanted += f" returning {expected.returns!r}"
            if count > 0:
                actual += f" returning {expected.returns!r}"
        return Failure(format_call(expected.tool, expected.args), wanted, actual)

    # The arguments are wrong. Show only those the test asks for, from the last call.
    same_args = [call for call in same_tool if args_match(call.args, expected.args)]
    if not same_args:
        last_args = same_tool[-1].args
        shown_args = {name: last_args[name] for name in expected.args if name in last_args}
        return Failure(expected.tool, format_args(expected.args), truncate(format_args(shown_args)))

    # The returned value is wrong.
    last = same_args[-1]
    where = truncate(format_call(last.tool, last.args))
    return Failure(where, repr(expected.returns), last.error or truncate(repr(last.result)))


def format_count(count: int) -> str:
    """Such as no calls, 1 call or 2 calls."""
    if count == 0:
        return "no calls"
    return "1 call" if count == 1 else f"{count} calls"


def check_verify(verify: str, run: Run) -> list[Failure]:
    """The customer's own function must have returned True."""
    if run.verify_error is None and run.verify_result is True:
        return []
    return [Failure(verify, "True", run.verify_error or truncate(repr(run.verify_result)))]


def truncate(text: str) -> str:
    """Cut off a long text."""
    return text if len(text) <= 80 else f"{text[:80]}..."
