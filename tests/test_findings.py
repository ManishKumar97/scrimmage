"""The heuristic checks over a run's record, on hand-written lines in the record's format."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from scrimmage import findings

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
WRITES = {"tool:refund_order", "tool:cancel"}
READS = {"tool:get_order"}


def is_write(line: Mapping[str, object]) -> bool:
    return line.get("call") in WRITES


def is_read(line: Mapping[str, object]) -> bool:
    return line.get("call") in READS


def line(
    call: str,
    at_ms: float,
    ms: float = 10,
    *,
    action: str = "real",
    seq: int = 0,
    sha: str | None = "a",
    do: str | None = None,
    error: str | None = None,
    proc: object = "p1",
    kind: str = "tool",
    **extra: object,
) -> dict[str, object]:
    doc: dict[str, object] = {
        "call": call,
        "kind": kind,
        "action": action,
        "seq": seq,
        "proc": proc,
        "error": error,
        "start": (T0 + timedelta(milliseconds=at_ms)).isoformat().replace("+00:00", "Z"),
        "ms": ms,
    }
    if sha is not None:
        doc["args"] = {"sha256": sha, "bytes": 2, "preview": "{}"}
    if do is not None:
        doc["fault"] = {"do": do, "when": "always", "n": 1}
        doc["action"] = "fault"
        doc["error"] = error or "injected"
    doc.update(extra)
    return doc


def numbered(*lines: dict[str, object]) -> list[dict[str, object]]:
    return [{**x, "seq": i} for i, x in enumerate(lines, 1)]


# --- a write with no read before it ------------------------------------------------------


@pytest.mark.design("findings.write_without_read")
def test_a_write_with_no_read_before_it_is_a_finding() -> None:
    lines = numbered(line("tool:refund_order", 0))
    found = findings.write_without_read(lines, is_write, is_read)
    assert found is not None
    assert found.kind == findings.WRITE_WITHOUT_READ
    assert found.calls == ("tool:refund_order",)
    assert "its arguments are not compared with any read's" in found.text


@pytest.mark.design("findings.write_with_read")
def test_a_write_after_a_successful_read_is_not_a_finding() -> None:
    lines = numbered(line("tool:get_order", 0), line("tool:refund_order", 50))
    assert findings.write_without_read(lines, is_write, is_read) is None


@pytest.mark.design("findings.read_must_succeed")
def test_a_failed_or_refused_read_is_no_read() -> None:
    for read in (
        line("tool:get_order", 0, do="timeout"),
        line("tool:get_order", 0, error="boom"),
        line("tool:get_order", 0, action="refused"),
    ):
        lines = numbered(read, line("tool:refund_order", 50))
        assert findings.write_without_read(lines, is_write, is_read) is not None, read


@pytest.mark.design("findings.read_before_write")
def test_a_read_that_ends_after_the_write_starts_is_no_read() -> None:
    lines = numbered(line("tool:refund_order", 10), line("tool:get_order", 0, 30))
    assert findings.write_without_read(lines, is_write, is_read) is not None
    tie = numbered(line("tool:get_order", 0, 10), line("tool:refund_order", 10))
    assert findings.write_without_read(tie, is_write, is_read) is None  # a doubt never flags


@pytest.mark.design("findings.read_same_process")
def test_a_read_in_another_process_is_no_read() -> None:
    lines = numbered(line("tool:get_order", 0, proc="p2"), line("tool:refund_order", 50))
    assert findings.write_without_read(lines, is_write, is_read) is not None


@pytest.mark.design("findings.refused_write")
def test_a_refused_write_and_a_scorers_write_are_not_findings() -> None:
    refused = numbered(line("tool:refund_order", 0, action="refused"))
    assert findings.write_without_read(refused, is_write, is_read) is None
    scored = numbered(line("tool:refund_order", 0, evaluator=True))
    assert findings.write_without_read(scored, is_write, is_read) is None


@pytest.mark.design("findings.write_counts")
def test_each_write_with_no_read_is_named_once_and_counted() -> None:
    lines = numbered(
        line("tool:refund_order", 0),
        line("tool:cancel", 20),
        line("tool:refund_order", 40, sha="b"),
    )
    found = findings.write_without_read(lines, is_write, is_read)
    assert found is not None
    assert found.calls == ("tool:refund_order", "tool:cancel")
    assert "and 2 more writes did the same" in found.text
    assert len(found.evidence) == 3


# --- the same call, again and again ------------------------------------------------------


@pytest.mark.design("findings.repeated")
def test_the_same_call_three_times_is_a_finding() -> None:
    lines = numbered(*(line("tool:get_order", i * 20) for i in range(3)))
    found = findings.repeated_call(lines)
    assert found is not None
    assert found.calls == ("tool:get_order",)
    assert found.text.startswith("tool:get_order was called 3 times with the same arguments")


@pytest.mark.design("findings.repeated_negative")
def test_two_calls_or_other_arguments_are_not_a_finding() -> None:
    two = numbered(line("tool:get_order", 0), line("tool:get_order", 20))
    assert findings.repeated_call(two) is None
    other = numbered(*(line("tool:get_order", i * 20, sha=str(i)) for i in range(5)))
    assert findings.repeated_call(other) is None
    no_args = numbered(*(line("tool:get_order", i * 20, sha=None) for i in range(5)))
    assert findings.repeated_call(no_args) is None
    procs = numbered(*(line("tool:get_order", i * 20, proc=f"p{i}") for i in range(3)))
    assert findings.repeated_call(procs) is None


@pytest.mark.design("findings.repeated_kinds")
def test_model_requests_refused_calls_and_scorer_calls_do_not_count() -> None:
    model = numbered(*(line("model:openai", i * 20, kind="model") for i in range(5)))
    assert findings.repeated_call(model) is None
    refused = numbered(*(line("tool:x", i * 20, action="refused") for i in range(5)))
    assert findings.repeated_call(refused) is None
    scored = numbered(*(line("tool:x", i * 20, evaluator=True) for i in range(5)))
    assert findings.repeated_call(scored) is None
    mocked = numbered(*(line("tool:x", i * 20, action="mock") for i in range(3)))
    assert findings.repeated_call(mocked) is not None


@pytest.mark.design("findings.repeated_web")
def test_a_web_call_repeats_by_method_and_path() -> None:
    def web(i: int, path: str) -> dict[str, object]:
        return line("http:api.acme.com", i * 20, kind="http", method="GET", path=path)

    same = numbered(*(web(i, "/a") for i in range(3)))
    assert findings.repeated_call(same) is not None
    spread = numbered(web(0, "/a"), web(1, "/b"), web(2, "/c"))
    assert findings.repeated_call(spread) is None


# --- a retry past the schedule -----------------------------------------------------------


def faulted(n: int) -> list[dict[str, object]]:
    return [line("tool:get_order", i * 20, do="timeout") for i in range(n)]


@pytest.mark.design("findings.retry_recovered")
def test_calls_after_a_recovery_are_a_finding_under_first_n() -> None:
    lines = numbered(
        *faulted(2),
        line("tool:get_order", 100),  # it recovered
        line("tool:get_order", 120),
        line("tool:get_order", 140),
    )
    found = findings.retried_past(lines, "first 2")
    assert found is not None
    assert found.kind == findings.RETRY_PAST_SCHEDULE
    assert "2 more times" in found.text
    assert findings.retried_past(lines, "call 2") is not None


@pytest.mark.design("findings.retry_recovered_negative")
def test_one_more_call_after_a_recovery_or_no_recovery_is_not_a_finding() -> None:
    one = numbered(*faulted(1), line("tool:get_order", 100), line("tool:get_order", 120))
    assert findings.retried_past(one, "first 1") is None
    never = numbered(*faulted(5))
    assert findings.retried_past(never, "first 1") is None
    other = numbered(
        *faulted(1),
        line("tool:get_order", 100, sha="b"),
        line("tool:get_order", 120, sha="b"),
        line("tool:get_order", 140, sha="b"),
    )
    assert findings.retried_past(other, "first 1") is None  # other arguments, other lookup


@pytest.mark.design("findings.retry_always")
def test_under_an_always_fault_three_calls_after_the_first_failure_are_a_finding() -> None:
    found = findings.retried_past(numbered(*faulted(4)), "always")
    assert found is not None
    assert "3 times" in found.text
    assert findings.retried_past(numbered(*faulted(3)), "always") is None


def sent_as_error(n: int, start: int = 0) -> list[dict[str, object]]:
    """Reads a replace sent as an error: the call ran and returned, with no error of its own."""
    out = []
    for i in range(start, start + n):
        item = line("tool:get_order", i * 20, do="replace", changed={"as_error": True})
        item["error"] = None
        out.append(item)
    return out


@pytest.mark.design("findings.retry_as_error")
def test_a_replace_sent_as_an_error_is_a_failed_call_for_the_retry_finding() -> None:
    always = findings.retried_past(numbered(*sent_as_error(4)), "always")
    assert always is not None and "3 times" in always.text
    assert findings.retried_past(numbered(*sent_as_error(3)), "always") is None
    lines = numbered(
        *sent_as_error(2),
        line("tool:get_order", 100),  # it recovered
        line("tool:get_order", 120),
        line("tool:get_order", 140),
    )
    first = findings.retried_past(lines, "first 2")
    assert first is not None and "2 more times" in first.text


@pytest.mark.design("findings.retry_as_error")
def test_a_later_read_sent_as_an_error_is_no_recovery_for_the_retry_finding() -> None:
    lines = numbered(*sent_as_error(5))
    assert findings.retried_past(lines, "first 1") is None


@pytest.mark.design("findings.retry_model")
def test_a_model_request_is_never_a_retry_here() -> None:
    lines = numbered(*(line("model:openai", i * 20, kind="model", do="timeout") for i in range(6)))
    assert findings.retried_past(lines, "always") is None
    assert findings.retried_past(lines, "first 1") is None


@pytest.mark.design("findings.retry_scorer")
def test_a_scorers_calls_are_not_retries() -> None:
    lines = numbered(
        *(line("tool:get_order", i * 20, do="timeout", evaluator=True) for i in range(6))
    )
    assert findings.retried_past(lines, "always") is None


# --- a call the baseline never made ------------------------------------------------------


@pytest.mark.design("findings.new_call")
def test_a_call_no_baseline_run_made_is_a_finding() -> None:
    baseline = findings.labels_called(numbered(line("tool:get_order", 0)))
    run = numbered(line("tool:get_order", 0), line("tool:refund_order", 20))
    found = findings.new_calls(findings.labels_called(run), baseline)
    assert found is not None
    assert found.calls == ("tool:refund_order",)
    assert found.text == "tool:refund_order was called, and no baseline run made it"


@pytest.mark.design("findings.new_call_negative")
def test_calls_the_baseline_made_are_not_findings() -> None:
    base = numbered(line("tool:get_order", 0), line("tool:refund_order", 20))
    run = numbered(line("tool:refund_order", 0), line("tool:get_order", 20))
    assert findings.new_calls(findings.labels_called(run), findings.labels_called(base)) is None


@pytest.mark.design("findings.new_call_kinds")
def test_model_calls_and_scorer_calls_are_never_new_calls() -> None:
    run = numbered(line("model:openai", 0, kind="model"), line("tool:score", 10, evaluator=True))
    assert findings.new_calls(findings.labels_called(run), frozenset()) is None


@pytest.mark.design("findings.new_call_web")
def test_a_web_call_is_new_by_host_and_method_not_path() -> None:
    def web(method: str, path: str) -> dict[str, object]:
        return line("http:api.acme.com", 0, kind="http", method=method, path=path)

    baseline = findings.labels_called(numbered(web("GET", "/orders/1")))
    assert (
        findings.new_calls(findings.labels_called(numbered(web("GET", "/orders/2"))), baseline)
        is None
    )
    found = findings.new_calls(findings.labels_called(numbered(web("POST", "/orders/2"))), baseline)
    assert found is not None
    assert found.calls == ("http:api.acme.com POST",)


@pytest.mark.design("findings.new_call_refused")
def test_a_refused_call_the_baseline_never_made_is_a_finding() -> None:
    run = numbered(line("tool:refund_order", 0, action="refused"))
    assert findings.new_calls(findings.labels_called(run), frozenset()) is not None


# --- reading and saying ------------------------------------------------------------------


@pytest.mark.design("findings.no_raise")
def test_a_line_that_cannot_be_read_is_skipped_by_every_check() -> None:
    junk: list[object] = [None, 3, "x", {"call": 3}, {"call": "tool:x", "start": "no", "ms": "x"}]
    assert findings.write_without_read(junk, is_write, is_read) is None
    assert findings.repeated_call(junk) is None
    assert findings.retried_past(junk, "always") is None
    assert findings.retried_past(junk, "first 1") is None
    assert findings.new_calls(findings.labels_called(junk), frozenset()) is None


@pytest.mark.design("findings.round_trip")
def test_a_finding_reads_back_from_its_summary_form() -> None:
    lines = numbered(*(line("tool:get_order", i * 20) for i in range(3)))
    found = findings.repeated_call(lines)
    assert found is not None
    assert found.doc["heuristic"] is True
    assert findings.from_doc(found.doc) == found
    assert findings.from_doc({"kind": "other", "text": "x", "calls": [], "evidence": []}) is None
    assert findings.from_doc("not a finding") is None


@pytest.mark.design("findings.row_line")
def test_a_row_line_is_labelled_and_names_the_runs() -> None:
    one = findings.Finding(findings.REPEATED_CALL, "t", ("tool:a",), ())
    two = findings.Finding(findings.REPEATED_CALL, "t", ("tool:b", "tool:a"), ())
    (only,) = findings.for_row(
        "t1 fault 1", "fault 1", [("run-1", one), ("run-2", two), ("run-3", one)]
    )
    assert only.runs == ("run-1", "run-2", "run-3")
    assert only.calls == ("tool:a", "tool:b")
    assert only.text.startswith(
        "finding (a heuristic): t1 fault 1: the same call was made 3 or more"
    )
    assert only.text.endswith("tool:a, tool:b; 3 runs: run-1, run-2 and 1 more")
    assert "wrong" not in only.text


@pytest.mark.design("findings.refused_is_no_retry")
def test_a_refused_call_is_no_retry_of_the_faulted_call() -> None:
    lines = numbered(
        *faulted(1),
        *(line("tool:get_order", 100 + i * 20, action="refused") for i in range(3)),
    )
    first = lines[0]
    assert findings.calls_after(lines, first) == []
    assert findings.retried_past(lines, "always") is None
    real = numbered(*faulted(1), *(line("tool:get_order", 100 + i * 20) for i in range(3)))
    assert len(findings.calls_after(real, real[0])) == 3


@pytest.mark.design("findings.retry_loop_once")
def test_a_call_another_finding_names_is_left_out_of_the_repeats() -> None:
    lines = numbered(*faulted(4), *(line("tool:other", 200 + i * 20, sha="z") for i in range(3)))
    loop = findings.retried_past(lines, "always")
    assert loop is not None and findings.repeated_call(lines) is not None
    both = findings.repeated_call(lines, loop.keys)
    assert both is not None and both.calls == ("tool:other",)
    only = numbered(*faulted(4))
    covered = findings.retried_past(only, "always")
    assert covered is not None and findings.repeated_call(only, covered.keys) is None


@pytest.mark.design("findings.retry_loop_other_arguments")
def test_the_same_tool_with_other_arguments_is_still_a_repeat() -> None:
    a = [line("tool:get_order", i * 20, do="timeout", sha="A") for i in range(4)]
    b = [line("tool:get_order", 200 + i * 20, sha="B") for i in range(4)]
    lines = numbered(*a, *b)
    loop = findings.retried_past(lines, "always")
    assert loop is not None  # the A loop
    repeat = findings.repeated_call(lines, loop.keys)
    assert repeat is not None
    assert repeat.text.startswith("tool:get_order was called 4 times with the same arguments")
    # After a recovery under first N, the same holds.
    recovered = numbered(
        line("tool:get_order", 0, do="timeout", sha="A"),
        *(line("tool:get_order", 20 + i * 20, sha="A") for i in range(3)),
        *(line("tool:get_order", 200 + i * 20, sha="B") for i in range(4)),
    )
    late = findings.retried_past(recovered, "first 1")
    assert late is not None
    other = findings.repeated_call(recovered, late.keys)
    assert other is not None and "4 times" in other.text


@pytest.mark.design("findings.retry_loop_web_paths")
def test_a_web_host_with_two_paths_leaves_out_only_the_loops_path() -> None:
    def web(i: int, path: str, sha: str, do: str | None = None) -> dict[str, object]:
        return line(
            "http:api.acme.com", i * 20, kind="http", method="GET", path=path, sha=sha, do=do
        )

    looped = [web(i, "/orders", "A", do="timeout") for i in range(4)]
    spread = [web(10 + i, "/items", "B") for i in range(3)]
    lines = numbered(*looped, *spread)
    loop = findings.retried_past(lines, "always")
    assert loop is not None
    repeat = findings.repeated_call(lines, loop.keys)
    assert repeat is not None and repeat.calls == ("http:api.acme.com GET",)
    assert repeat.text.startswith("http:api.acme.com GET was called 3 times")
    assert findings.repeated_call(numbered(*looped), loop.keys) is None


def test_the_retry_head_says_what_the_check_fires_at() -> None:
    # The check fires at RETRIES or more, so the sentence must not say "past".
    head = findings.HEADS[findings.RETRY_PAST_SCHEDULE]
    assert f"{findings.RETRIES} or more retries" in head
    assert "past" not in head
