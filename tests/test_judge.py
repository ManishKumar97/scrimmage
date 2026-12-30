"""Tests of judge.py. They give it a finished run, so they start no process."""

from typing import Any

import pytest

from scrimmage.config import Expect, ExpectedCall
from scrimmage.judge import Failure, check_answer, check_calls, check_verify, find_failures
from scrimmage.runner import Run
from scrimmage.tool_calls import ToolCall, ToolKind

CALLS = [
    ToolCall("bank:charge", ToolKind.FAULT, {"card": "A", "euros": 5}, error="TimeoutError: slow"),
    ToolCall("bank:charge", ToolKind.REAL, {"card": "A", "euros": 5}, result="paid"),
    ToolCall("bank:charge", ToolKind.REAL, {"card": "B", "euros": 7}, result="refused"),
]


@pytest.mark.parametrize(
    ("texts", "result", "failures"),
    [
        (["1234", "shipped"], "Order 1234 is shipped.", []),
        (["Shipped"], "It is shipped.", [Failure("answer", "'Shipped'", "'It is shipped.'")]),
        (["42"], {"ticket": 42}, []),
        (["None"], None, [Failure("answer", "'None'", "None")]),
        (["b"], "a" * 100, [Failure("answer", "'b'", f"'{'a' * 79}...")]),
        ([], None, []),
    ],
)
def test_each_text_must_be_in_the_answer(
    texts: list[str], result: Any, failures: list[Failure]
) -> None:
    assert check_answer(texts, result) == failures


@pytest.mark.parametrize(
    "expected",
    [
        ExpectedCall("bank:charge", {}, returns=None, times=None),
        ExpectedCall("bank:charge", {}, returns=None, times=3),
        ExpectedCall("bank:charge", {"card": "B"}, returns=None, times=1),
        ExpectedCall("bank:charge", {"card": "A"}, returns="paid", times=1),
        ExpectedCall("bank:refund", {}, returns=None, times=0),
    ],
)
def test_an_expected_call_that_was_made_is_no_failure(expected: ExpectedCall) -> None:
    assert check_calls([expected], CALLS) == []


@pytest.mark.parametrize(
    ("expected", "failure"),
    [
        (
            ExpectedCall("bank:refund", {"card": "A"}, returns=None, times=None),
            Failure("bank:refund(card='A')", "a call", "no calls"),
        ),
        (
            ExpectedCall("bank:refund", {}, returns=True, times=2),
            Failure("bank:refund", "2 calls returning True", "no calls"),
        ),
        (
            ExpectedCall("bank:charge", {"card": "C"}, returns=None, times=None),
            Failure("bank:charge", "(card='C')", "(card='B')"),
        ),
        (
            ExpectedCall("bank:charge", {"colour": "red"}, returns=None, times=None),
            Failure("bank:charge", "(colour='red')", "()"),
        ),
        (
            ExpectedCall("bank:charge", {"card": "B"}, returns="paid", times=1),
            Failure("bank:charge(card='B', euros=7)", "'paid'", "'refused'"),
        ),
        (
            ExpectedCall("bank:charge", {"card": "A"}, returns=None, times=1),
            Failure("bank:charge(card='A')", "1 call", "2 calls"),
        ),
        (
            ExpectedCall("bank:charge", {}, returns=None, times=0),
            Failure("bank:charge", "no calls", "3 calls"),
        ),
        (
            ExpectedCall("bank:charge", {}, returns="paid", times=2),
            Failure("bank:charge", "2 calls returning 'paid'", "1 call returning 'paid'"),
        ),
    ],
)
def test_an_expected_call_that_was_not_made_is_a_failure(
    expected: ExpectedCall, failure: Failure
) -> None:
    assert check_calls([expected], CALLS) == [failure]


def test_a_returned_1_is_not_true() -> None:
    expected = ExpectedCall("bank:is_open", {}, returns=True, times=None)
    calls = [ToolCall("bank:is_open", ToolKind.REAL, {}, result=1)]
    assert check_calls([expected], calls) == [Failure("bank:is_open", "True", "1")]


def test_a_failed_call_shows_its_error() -> None:
    expected = ExpectedCall("bank:charge", {}, returns="paid", times=None)
    assert check_calls([expected], CALLS[:1]) == [
        Failure("bank:charge(card='A', euros=5)", "'paid'", "TimeoutError: slow")
    ]


@pytest.mark.parametrize(
    ("run", "failures"),
    [
        (Run("Hi", None, verify_result=True), []),
        (Run("Hi", None, verify_result=1), [Failure("checks:verify", "True", "1")]),
        (Run("Hi", None, verify_result=None), [Failure("checks:verify", "True", "None")]),
        (
            Run("Hi", None, verify_error="OSError: no file"),
            [Failure("checks:verify", "True", "OSError: no file")],
        ),
    ],
)
def test_the_verify_function_must_return_true(run: Run, failures: list[Failure]) -> None:
    assert check_verify("checks:verify", run) == failures


def test_everything_in_expect_is_checked() -> None:
    refund = ExpectedCall("bank:refund", {}, returns=None, times=None)
    expect = Expect(answer_contains=["paid"], calls=[refund], verify="checks:verify")
    assert find_failures(expect, Run("Hi", None, CALLS, verify_result=False)) == [
        Failure("answer", "'paid'", "'Hi'"),
        Failure("bank:refund", "a call", "no calls"),
        Failure("checks:verify", "True", "False"),
    ]


def test_without_any_expectation_nothing_fails() -> None:
    assert find_failures(Expect([], [], verify=None), Run(None, None)) == []
