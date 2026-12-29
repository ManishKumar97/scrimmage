"""The text of the report that scrimmage test prints."""

import io

import pytest

from report_cases import CASES, FOLDER, GOLDEN, WEB_MISS, Case
from scrimmage.runner import report


def print_report(case: Case) -> str:
    """Return the exit code and the report, in the form of the saved files."""
    output = io.StringIO()
    code = report(case.config, case.results, FOLDER, output, case.runner)  # type: ignore[arg-type]
    return f"exit {code}\n{output.getvalue()}"


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_report_is_exactly_the_saved_text(name: str) -> None:
    assert print_report(CASES[name]()) == (GOLDEN / f"{name}.txt").read_text()


def test_every_saved_text_has_a_case() -> None:
    assert {path.stem for path in GOLDEN.glob("*.txt")} == set(CASES)


# Calls that no mock answered

TOOL_MISS: dict[str, object] = {
    "call": "tool:get_order",
    "action": "real",
    "reason": "arguments",
    "seen": '{"order_id": "1"}',
    "method": None,
    "path": None,
    "nearest": {
        "mock": 0,
        "args": '{"order_id": "2"}',
        "method": None,
        "path": None,
        "differs": ["order_id"],
        "differs_left_out": 0,
    },
}


def test_each_missed_mock_is_a_warning_that_calls_nothing_wrong() -> None:
    case = CASES["passing"]()
    case.results[0].misses = [
        TOOL_MISS,
        {**WEB_MISS, "action": "refused"},
        {**TOOL_MISS, "call": "tool:refund_order", "action": "refused", "reason": "no_mock"},
        {**TOOL_MISS, "call": "tool:get_stock", "reason": "unreadable"},
    ]
    output = print_report(case)
    order, stock, web, refund = [
        line for line in output.splitlines() if line.startswith("warning: ")
    ]
    assert 'tool:get_order with {"order_id": "1"} matched no mock and ran for real' in order
    assert "nearest mock (heuristic: " in order
    assert "tool:get_stock missed a mock" in stock
    assert "http:x.acme GET /a was refused" in web
    assert "nearest mock (heuristic: " in web
    assert "tool:refund_order" in refund and "was refused" in refund
    for word in ("wrong", "incorrect", "mistake in"):
        assert word not in output.lower()


def test_a_broken_rule_points_at_the_missed_mocks_of_its_runs() -> None:
    pointer = "(1 of these runs had a mock miss; see the warnings)"
    case = CASES["failing"]()
    assert pointer not in print_report(case)
    [run] = [result for result in case.results if result.run == "run-baseline-1"]
    run.misses = [TOOL_MISS]
    assert pointer in print_report(case)


# Web requests that Scrimmage could not stop


def ungated(library: str, host: str, method: str) -> dict[str, object]:
    return {"notice": "ungated", "library": library, "host": host, "method": method}


def test_a_test_whose_runs_sent_ungated_requests_gets_one_warning_line() -> None:
    case = CASES["passing"]()
    first, second, third, fourth, *_ = case.results
    for run in (first, second, third):
        run.notices = [ungated("requests", "api.acme.com", "POST")]
    fourth.notices = [ungated("urllib3", "files.acme.com", "GET")]
    first.outcome = "stopped"  # its request was sent all the same
    [warning] = [line for line in print_report(case).splitlines() if "around the gate" in line]
    assert warning.startswith(
        "warning: in test 'order-status' 4 runs sent web requests around the gate: "
        "requests to api.acme.com (POST), urllib3 to files.acme.com (GET); "
        "a write there is not stopped by Scrimmage. See https://"
    )
    assert warning.endswith("/limits/calls/#web-requests-and-recorded-mocks")


def test_a_read_through_an_ungated_client_is_not_called_a_write() -> None:
    case = CASES["passing"]()
    case.results[0].notices = [ungated("aiohttp", "api.acme.com", "GET")]
    [warning] = [line for line in print_report(case).splitlines() if "around the gate" in line]
    assert "1 run sent GET requests around the gate: aiohttp to api.acme.com (GET)" in warning
    assert "write" not in warning


def test_the_ungated_line_changes_neither_the_table_nor_the_exit_code() -> None:
    case = CASES["failing"]()
    before = print_report(case).splitlines()
    case.results[0].notices = [ungated("requests", "api.acme.com", "POST")]
    after = print_report(case).splitlines()
    assert len(after) == len(before) + 1
    assert [line for line in after if "around the gate" not in line] == before
