"""Tests of runner.py. Each one runs a small program from the folder programs.

The programs are not agents. They show the ways a function can take input and give a result.
"""

from pathlib import Path

from scrimmage import config
from scrimmage.runner import Run, run_agent
from scrimmage.tool_calls import ToolCall, ToolKind

PROGRAMS = Path(__file__).parent / "programs"


def run_all(program: str) -> list[Run]:
    """Run every test in the scrimmage.toml of a program."""
    settings = config.load(PROGRAMS / program / "scrimmage.toml")
    return [run_agent(settings, test) for test in settings.tests]


def test_a_text_comes_back() -> None:
    assert run_all("returns_a_text") == [
        Run("Order 1234 is shipped.", error=None),
        Run("Which order do you mean?", error=None),
    ]


def test_a_function_can_take_arguments_and_return_a_table() -> None:
    result = {"ticket": 42, "answer_in_hours": 1}
    assert run_all("takes_arguments") == [Run(result, error=None)]


def test_a_function_can_take_and_return_nothing_and_each_run_starts_fresh() -> None:
    assert run_all("takes_nothing") == [Run(None, error=None), Run(None, error=None)]


def test_a_function_can_be_async_and_return_an_object() -> None:
    result = "Report(topic='Python', pages=['Python for beginners'])"
    assert run_all("async_in_two_files") == [Run(result, error=None)]


def test_an_error_comes_back_as_text() -> None:
    assert run_all("raises_an_error") == [Run(None, "RuntimeError: no database")] * 2


def test_a_process_that_ends_early_says_so() -> None:
    error = "process exited with code 3"
    assert run_all("ends_its_process") == [Run(None, error)] * 2


def test_each_call_of_a_named_tool_is_recorded() -> None:
    [run] = run_all("calls_tools")
    assert run.result == "shipped"
    email = {"to": "ada@example.com", "text": "We could not charge you."}
    order = {"id": "1234", "status": "shipped"}
    closed = "ConnectionError: the bank is closed"
    assert run.calls == [
        ToolCall("tools:get_order", ToolKind.REAL, {"order_id": "1234"}, result=order),
        ToolCall("tools:charge", ToolKind.REAL, {"order_id": "1234"}, error=closed),
        ToolCall("tools:send_email", ToolKind.REAL, email, result="sent"),
    ]


def test_a_mock_or_a_fault_answers_in_place_of_the_tool() -> None:
    mocks, other_order, timeout, error = run_all("uses_mocks_and_faults")
    assert mocks.result == ["a mocked order", "a mocked email"]
    assert [call.kind for call in mocks.calls] == [ToolKind.MOCK, ToolKind.MOCK]

    # The mock is only for order 1234. The real tool must not run for another order.
    assert other_order.error == ("LookupError: no mock for tools:get_order(order_id='5678')")

    assert timeout.result == ["TimeoutError: tools:get_order timed out", "a mocked email"]
    assert error.result == ["RuntimeError: tools:get_order failed", "a real email"]
    assert [call.kind for call in timeout.calls] == [ToolKind.FAULT, ToolKind.MOCK]


def test_verify_gets_the_very_answer_and_the_real_tools() -> None:
    of_object, of_table, of_nothing, _, _ = run_all("verifies_the_answer")
    for run in (of_object, of_table, of_nothing):
        assert run.verify_error is None
        assert run.verify_result is True
        assert len(run.calls) == 1  # only the call of the agent, not the one of verify


def test_a_verify_that_fails_does_not_hide_the_run() -> None:
    _, _, _, fails, ends = run_all("verifies_the_answer")
    assert (fails.error, fails.verify_error) == (None, "OSError: no file")
    assert (ends.error, ends.verify_error) == (None, "SystemExit: 3")
    assert len(ends.calls) == 1
