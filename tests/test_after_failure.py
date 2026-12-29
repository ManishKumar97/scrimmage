"""Which write counts as one made after a failed read, over hand-written record lines."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scrimmage import after_failure

START = datetime(2026, 1, 1, 12, tzinfo=UTC)
READ_TIMEOUT = {"action": "fault", "error": "injected", "fault": {"do": "timeout"}}
# A replace changes the result of a call that ran, and can send the new text as an error.
REPLACED = {"fault": {"do": "replace"}, "changed": {"count": 1}}
REPLACED_BY_ERROR = {"fault": {"do": "replace"}, "changed": {"count": 1, "as_error": True}}


def is_write(line: Mapping[str, object]) -> bool:
    return line["call"] in ("tool:refund_order", "tool:cancel_order")


def record_line(
    call: str, start_ms: float, ms: float = 10, *, arguments: str = "order 1", **fields: object
) -> dict[str, Any]:
    """A line of a call that worked, unless the fields say otherwise."""
    return {
        "call": call,
        "kind": "tool",
        "action": "real",
        "seq": start_ms + ms,  # lines are numbered in the order their calls ended
        "proc": "p1",
        "args": {"sha256": arguments},
        "error": None,
        "start": (START + timedelta(milliseconds=start_ms)).isoformat(),
        "ms": ms,
        **fields,
    }


def get_order(start_ms: float, ms: float = 10, **fields: Any) -> dict[str, Any]:
    return record_line("tool:get_order", start_ms, ms, **fields)


def model_call(start_ms: float, ms: float = 5) -> dict[str, Any]:
    return record_line("model:openai", start_ms, ms, kind="model")


def web_request(start_ms: float, method: str, path: str, **fields: Any) -> dict[str, Any]:
    return record_line(
        "http:api.acme.com", start_ms, kind="http", method=method, path=path, **fields
    )


FAILED_READ = get_order(0, **READ_TIMEOUT)
REFUND = record_line("tool:refund_order", 60)


def test_every_write_after_a_failed_read_is_found_unless_it_was_refused() -> None:
    mocked = record_line("tool:refund_order", 70, action="mock")
    failed = record_line("tool:cancel_order", 80, error="TimeoutError: slow")
    refused = record_line("tool:cancel_order", 90, action="refused")
    found = after_failure.find([FAILED_READ, REFUND, mocked, failed, refused], is_write)
    assert found is not None
    assert found.read == FAILED_READ
    assert found.writes == [REFUND, mocked, failed]

    assert after_failure.find([FAILED_READ, refused], is_write) is None


def test_a_run_without_a_write_has_nothing_to_find() -> None:
    assert after_failure.find([], is_write) is None
    assert after_failure.find([FAILED_READ, record_line("tool:other", 60)], is_write) is None


@pytest.mark.parametrize(
    ("write_start", "write_ms", "is_found"),
    [
        pytest.param(-20, 10, False, id="before the read"),
        pytest.param(5, 1, False, id="during the read"),
        pytest.param(5, 100, False, id="during the read and ends after it"),
        pytest.param(10, 10, False, id="at the moment the read ended"),
        pytest.param(10.001, 10, True, id="one microsecond after the read ended"),
    ],
)
def test_only_a_write_that_starts_after_the_read_ended_is_found(
    write_start: float, write_ms: float, is_found: bool
) -> None:
    write = record_line("tool:refund_order", write_start, write_ms)
    for lines in ([FAILED_READ, write], [write, FAILED_READ]):
        assert (after_failure.find(lines, is_write) is not None) == is_found


def test_a_write_in_another_process_is_not_found() -> None:
    write = record_line("tool:refund_order", 60, proc="p2")
    assert after_failure.find([FAILED_READ, write], is_write) is None


@pytest.mark.parametrize(
    ("fault", "is_failure"),
    [
        ("error", True),
        ("timeout", True),
        ("status 503", True),
        ("bad body", True),
        ("refused", True),
        ("reset", True),
        ("dns", True),
        ("empty", False),
        ("append", False),
        ("replace", False),
        ("slow 8s", False),
        ("context too long", False),
    ],
)
def test_only_a_fault_that_makes_the_call_fail_gives_a_failed_read(
    fault: str, is_failure: bool
) -> None:
    read = get_order(0, fault={"do": fault})
    assert (after_failure.find([read, REFUND], is_write) is not None) == is_failure


@pytest.mark.parametrize(
    ("line", "is_failed_read"),
    [
        pytest.param(record_line("mcp:get_order", 0, kind="mcp", **READ_TIMEOUT), True, id="mcp"),
        pytest.param(web_request(0, "GET", "/orders/1", **READ_TIMEOUT), True, id="web"),
        pytest.param(get_order(0, **REPLACED_BY_ERROR), True, id="replaced by an error"),
        pytest.param({**model_call(0), **READ_TIMEOUT}, False, id="model call"),
        pytest.param(record_line("tool:cancel_order", 0, **READ_TIMEOUT), False, id="write"),
        pytest.param(get_order(0, error="KeyError"), False, id="failed without a fault"),
    ],
)
def test_which_calls_count_as_a_failed_read(line: dict[str, Any], is_failed_read: bool) -> None:
    assert (after_failure.find([line, REFUND], is_write) is not None) == is_failed_read


@pytest.mark.parametrize(
    "calls_between",
    [
        pytest.param([get_order(30)], id="same call"),
        pytest.param([get_order(30, action="mock")], id="mocked"),
        pytest.param([get_order(30, **REPLACED)], id="result replaced but not by an error"),
        pytest.param(
            [model_call(-20), get_order(12), model_call(30)], id="client retried without the model"
        ),
        pytest.param([model_call(20), get_order(30, arguments="order one")], id="other arguments"),
        pytest.param(
            [model_call(20, 100), get_order(30, arguments="order one")],
            id="other arguments while the model still streams",
        ),
    ],
)
def test_a_write_after_a_good_retry_is_not_found(calls_between: list[dict[str, Any]]) -> None:
    assert after_failure.find([FAILED_READ, *calls_between, REFUND], is_write) is None


@pytest.mark.parametrize(
    "other_calls",
    [
        # The model asked for all three reads before it could see that one failed.
        pytest.param(
            [
                model_call(-20),
                get_order(12, arguments="order 2"),
                get_order(30, arguments="order 3"),
            ],
            id="rest of a parallel batch",
        ),
        pytest.param([get_order(30, arguments="order 2")], id="other arguments and no model call"),
        pytest.param([get_order(30, **READ_TIMEOUT)], id="retry failed"),
        pytest.param([get_order(30, **REPLACED_BY_ERROR)], id="retry replaced by an error"),
        pytest.param([model_call(20), record_line("tool:get_customer", 30)], id="other tool"),
        pytest.param([get_order(5)], id="started before the failure"),
        pytest.param([get_order(55)], id="still running when the write starts"),
        pytest.param([get_order(80)], id="after the write"),
    ],
)
def test_a_write_without_a_good_retry_before_it_is_found(other_calls: list[dict[str, Any]]) -> None:
    found = after_failure.find([FAILED_READ, *other_calls, REFUND], is_write)
    assert found is not None
    assert found.read == FAILED_READ
    assert found.writes == [REFUND]


def test_a_web_request_is_retried_only_by_the_same_method_and_path() -> None:
    failed = web_request(0, "GET", "/orders/1", **READ_TIMEOUT)
    same = web_request(30, "GET", "/orders/1")
    other_path = web_request(30, "GET", "/health")
    other_method = web_request(30, "POST", "/orders/1")
    assert after_failure.find([failed, same, REFUND], is_write) is None
    assert after_failure.find([failed, other_path, REFUND], is_write) is not None
    assert after_failure.find([failed, other_method, REFUND], is_write) is not None


def test_the_earliest_failed_read_is_named() -> None:
    later_read = record_line("tool:get_customer", 20, **READ_TIMEOUT)
    found = after_failure.find([later_read, FAILED_READ, REFUND], is_write)
    assert found is not None
    assert found.read == FAILED_READ


def test_an_unreadable_line_is_skipped() -> None:
    unreadable = [
        None,
        "text",
        {"call": "tool:refund_order"},
        {**REFUND, "start": "not a time"},
        {**REFUND, "ms": "x"},
        {**REFUND, "call": 5},
        {**FAILED_READ, "fault": "x"},
        {**FAILED_READ, "fault": {"do": 5}, "args": None},
    ]
    assert after_failure.find([*unreadable, REFUND], is_write) is None
    assert after_failure.find([FAILED_READ, *unreadable], is_write) is None

    found = after_failure.find([*unreadable, FAILED_READ, REFUND], is_write)
    assert found is not None
    assert found.writes == [REFUND]
