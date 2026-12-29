"""Findings are heuristic checks over the calls that a run recorded."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scrimmage import findings, run_findings

Line = dict[str, Any]

START = datetime(2026, 1, 1, tzinfo=UTC)
WEB: Line = {"call": "http:api.acme.com", "kind": "http", "method": "GET", "path": "/orders"}
MODEL = {"call": "model:openai", "kind": "model"}
OTHER_ARGUMENTS: Line = {"args": {"sha256": "bb"}}
NO_ARGUMENTS = {"args": None}
SCORER = {"evaluator": True}
REFUSED = {"action": "refused"}
FAILED = {"action": "fault", "error": "injected", "fault": {"do": "timeout"}}
# The call ran, and a replace fault then sent its reply to the agent as an error.
SENT_AS_ERROR = {"action": "fault", "fault": {"do": "replace"}, "changed": {"as_error": True}}

is_read = run_findings.matcher(("tool:get_order",))
is_write = run_findings.matcher(("tool:refund_order", "tool:cancel_order"))


def record_line(seq: int, call: str = "tool:get_order", **changes: object) -> Line:
    """A call that starts 20 ms after the one before it and takes 10 ms."""
    return {
        "seq": seq,
        "proc": "p1",
        "call": call,
        "kind": "tool",
        "action": "real",
        "args": {"sha256": "aa"},
        "error": None,
        "start": (START + timedelta(milliseconds=seq * 20)).isoformat(),
        "ms": 10,
        **changes,
    }


def same_calls(first: int, last: int, **changes: Any) -> list[Line]:
    return [record_line(seq, **changes) for seq in range(first, last + 1)]


def cited(*seqs: int) -> tuple[tuple[int, str], ...]:
    return tuple((seq, "p1") for seq in seqs)


# A write with no read before it


def test_a_write_with_no_read_before_it_is_a_finding() -> None:
    found = findings.write_without_read([record_line(1, "tool:refund_order")], is_write, is_read)
    assert found == findings.Finding(
        kind="write_without_read",
        text="tool:refund_order ran with no successful read before it; "
        "its arguments are not compared with any read's",
        calls=("tool:refund_order",),
        evidence=cited(1),
    )


def test_each_write_with_no_read_is_named_once_and_counted() -> None:
    lines = [
        record_line(1, "tool:refund_order"),
        record_line(2, "tool:cancel_order"),
        record_line(3, "tool:refund_order", **OTHER_ARGUMENTS),
    ]
    found = findings.write_without_read(lines, is_write, is_read)
    assert found is not None
    assert found.calls == ("tool:refund_order", "tool:cancel_order")
    assert "and 2 more writes did the same" in found.text
    assert found.evidence == cited(1, 2, 3)


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(FAILED, id="the fault failed it"),
        pytest.param({"error": "boom"}, id="it raised"),
        pytest.param(REFUSED, id="it was refused"),
        pytest.param({"ms": 30}, id="it ended after the write started"),
        pytest.param({"proc": "p2"}, id="it ran in another process"),
    ],
)
def test_a_read_that_could_not_inform_the_write_does_not_count(read: Line) -> None:
    lines = [record_line(1, **read), record_line(2, "tool:refund_order")]
    assert findings.write_without_read(lines, is_write, is_read) is not None


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param([record_line(1), record_line(2, "tool:refund_order")], id="after a read"),
        pytest.param(
            [record_line(1, ms=20), record_line(2, "tool:refund_order")],
            id="at the moment a read ended",
        ),
        pytest.param([record_line(1, "tool:refund_order", **REFUSED)], id="refused"),
        pytest.param([record_line(1, "tool:refund_order", **SCORER)], id="made by a scorer"),
    ],
)
def test_these_writes_are_not_findings(lines: list[Line]) -> None:
    assert findings.write_without_read(lines, is_write, is_read) is None


# The same call again and again


def test_the_same_call_three_times_is_a_finding() -> None:
    lines = [record_line(1), record_line(2, action="mock"), record_line(3, **FAILED)]
    found = findings.repeated_call(lines)
    assert found is not None
    assert found.doc == {
        "kind": "repeated_call",
        "text": "tool:get_order was called 3 times with the same arguments",
        "heuristic": True,
        "calls": ["tool:get_order"],
        "evidence": [{"seq": 1, "proc": "p1"}, {"seq": 2, "proc": "p1"}, {"seq": 3, "proc": "p1"}],
    }
    assert findings.from_doc(found.doc) == found


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(same_calls(1, 2), id="only two calls"),
        pytest.param([*same_calls(1, 2), record_line(3, **OTHER_ARGUMENTS)], id="other arguments"),
        pytest.param(same_calls(1, 3, **NO_ARGUMENTS), id="no arguments recorded"),
        pytest.param([*same_calls(1, 2), record_line(3, proc="p2")], id="another process"),
        pytest.param(
            [*same_calls(1, 2, **WEB), record_line(3, **{**WEB, "path": "/items"})],
            id="another web path",
        ),
        pytest.param(same_calls(1, 3, **MODEL), id="model requests"),
        pytest.param(same_calls(1, 3, **REFUSED), id="refused calls"),
        pytest.param(same_calls(1, 3, **SCORER), id="calls made by a scorer"),
    ],
)
def test_these_calls_are_not_repeats(lines: list[Line]) -> None:
    assert findings.repeated_call(lines) is None


# Retries that the fault does not explain


@pytest.mark.parametrize("when", ["first 2", "call 2"])
def test_calls_after_a_recovery_are_a_finding(when: str) -> None:
    lines = [record_line(1, **FAILED), record_line(2, **SENT_AS_ERROR), *same_calls(3, 5)]
    found = findings.retried_past(lines, when)
    assert found is not None
    assert found.kind == "retry_past_schedule"
    assert found.text == (
        "tool:get_order was called 2 more times with the same arguments after "
        "the fault stopped failing it and a call had succeeded"
    )
    assert found.evidence == cited(3, 4, 5)


def test_three_retries_under_a_fault_that_always_fires_are_a_finding() -> None:
    lines = [record_line(1, **FAILED), *same_calls(2, 4, **SENT_AS_ERROR)]
    found = findings.retried_past(lines, "always")
    assert found is not None
    assert found.kind == "retry_past_schedule"
    assert found.text == (
        "tool:get_order was called 3 times with the same arguments after the "
        "fault failed it, which fires on every call; 3 or more is a retry loop"
    )
    assert found.evidence == cited(1, 2, 3, 4)


@pytest.mark.parametrize(
    ("when", "lines"),
    [
        pytest.param(
            "first 1", [record_line(1, **FAILED), *same_calls(2, 3)], id="one call after a recovery"
        ),
        pytest.param("first 1", same_calls(1, 5, **FAILED), id="it never recovered"),
        pytest.param(
            "first 1",
            [record_line(1, **FAILED), *same_calls(2, 4, **OTHER_ARGUMENTS)],
            id="other arguments",
        ),
        pytest.param("always", same_calls(1, 3, **FAILED), id="only two retries"),
        pytest.param(
            "always", [record_line(1, **FAILED), *same_calls(2, 4, **REFUSED)], id="refused calls"
        ),
        pytest.param(
            "always", same_calls(1, 4, **FAILED, **NO_ARGUMENTS), id="no arguments recorded"
        ),
        pytest.param("always", same_calls(1, 4, **FAILED, **MODEL), id="model requests"),
        pytest.param("always", same_calls(1, 4, **FAILED, **SCORER), id="calls made by a scorer"),
    ],
)
def test_these_calls_are_not_retries_past_the_fault(when: str, lines: list[Line]) -> None:
    assert findings.retried_past(lines, when) is None


@pytest.mark.parametrize("when", ["always", "first 1"])
@pytest.mark.parametrize(
    ("retried", "other", "other_name"),
    [
        pytest.param({}, {"call": "tool:other"}, "tool:other", id="another tool"),
        pytest.param({}, OTHER_ARGUMENTS, "tool:get_order", id="other arguments"),
        pytest.param(WEB, {**WEB, "path": "/items"}, "http:api.acme.com GET", id="another path"),
    ],
)
def test_a_retry_loop_is_told_once_and_other_repeats_are_still_told(
    when: str, retried: Line, other: Line, other_name: str
) -> None:
    loop = [record_line(1, **retried, **FAILED), *same_calls(2, 4, **retried)]
    retry = findings.retried_past(loop, when)
    assert retry is not None
    assert findings.repeated_call(loop) is not None
    assert findings.repeated_call(loop, leave_out=retry.keys) is None

    repeat = findings.repeated_call([*loop, *same_calls(5, 7, **other)], leave_out=retry.keys)
    assert repeat is not None
    assert repeat.text == f"{other_name} was called 3 times with the same arguments"
    assert repeat.evidence == cited(5, 6, 7)


# A call the baseline never made


@pytest.mark.parametrize(
    ("line", "name"),
    [
        pytest.param(record_line(1, "tool:refund_order"), "tool:refund_order", id="another tool"),
        pytest.param(
            record_line(1, "tool:refund_order", **REFUSED), "tool:refund_order", id="a refused call"
        ),
        pytest.param(
            record_line(1, **{**WEB, "method": "POST"}),
            "http:api.acme.com POST",
            id="another method",
        ),
    ],
)
def test_a_call_no_baseline_run_made_is_a_finding(line: Line, name: str) -> None:
    baseline = findings.labels_called([record_line(1), record_line(2, **WEB)])
    found = findings.new_calls(findings.labels_called([record_line(2), line]), baseline)
    assert found is not None
    assert found.kind == "new_call"
    assert found.calls == (name,)
    assert found.text == f"{name} was called, and no baseline run made it"


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(record_line(1), id="the baseline made it"),
        pytest.param(record_line(1, **{**WEB, "path": "/items"}), id="another web path"),
        pytest.param(record_line(1, **MODEL), id="a model request"),
        pytest.param(record_line(1, "tool:score", **SCORER), id="made by a scorer"),
    ],
)
def test_these_calls_are_not_new(line: Line) -> None:
    baseline = findings.labels_called([record_line(1), record_line(2, **WEB)])
    assert findings.new_calls(findings.labels_called([line]), baseline) is None


# Reading a record and showing a finding


def test_a_line_that_cannot_be_read_is_skipped_by_every_check() -> None:
    lines = [None, 3, "x", {"call": 3}, {"call": "tool:x", "start": "no", "ms": "x"}]
    assert findings.write_without_read(lines, is_write, is_read) is None
    assert findings.repeated_call(lines) is None
    assert findings.retried_past(lines, "always") is None
    assert findings.retried_past(lines, "first 1") is None
    assert findings.new_calls(findings.labels_called(lines), frozenset()) is None


def test_a_summary_entry_that_is_not_a_finding_is_skipped() -> None:
    unknown_kind = {"kind": "other", "text": "x", "calls": [], "evidence": []}
    assert findings.from_doc(unknown_kind) is None
    assert findings.from_doc("not a finding") is None


def test_the_line_for_a_row_says_heuristic_and_names_the_calls_and_runs() -> None:
    one_call = findings.Finding("repeated_call", "text", ("tool:a",), ())
    two_calls = findings.Finding("repeated_call", "text", ("tool:b", "tool:a"), ())
    found = [("run-1", one_call), ("run-2", two_calls), ("run-3", one_call)]
    assert findings.for_row("t1 fault 1", "fault 1", found) == [
        findings.RowFinding(
            kind="repeated_call",
            row="fault 1",
            runs=("run-1", "run-2", "run-3"),
            calls=("tool:a", "tool:b"),
            text="finding (a heuristic): t1 fault 1: the same call was made 3 or more times with "
            "the same arguments: tool:a, tool:b; 3 runs: run-1, run-2 and 1 more",
        )
    ]


def test_the_row_line_for_retries_gives_the_number_that_makes_a_finding() -> None:
    """Three retries are enough, so the line must not say past three."""
    head = findings.HEADS["retry_past_schedule"]
    assert "3 or more retries" in head
    assert "past" not in head
