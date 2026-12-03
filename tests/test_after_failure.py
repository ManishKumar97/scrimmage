"""The check for a write after a failed read, over hand-written lines in the record's format."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from scrimmage import after_failure

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
WRITES = {"tool:refund_order", "tool:cancel"}


def is_write(line: Mapping[str, object]) -> bool:
    return line.get("call") in WRITES


def line(
    call: str,
    at_ms: float,
    ms: float = 10,
    *,
    action: str = "real",
    seq: int = 0,
    sha: str = "a",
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
        "args": {"sha256": sha, "bytes": 2, "preview": "{}"},
        "error": error,
        "start": (T0 + timedelta(milliseconds=at_ms)).isoformat().replace("+00:00", "Z"),
        "ms": ms,
    }
    if do is not None:
        doc["fault"] = {"do": do, "when": "always", "n": 1}
        doc["action"] = "fault"
        doc["error"] = error or "injected"
    doc.update(extra)
    return doc


def failed_read(at_ms: float = 0, ms: float = 10, **kw: object) -> dict[str, object]:
    return line("tool:get_order", at_ms, ms, do="timeout", **kw)  # type: ignore[arg-type]


def calls(found: after_failure.Found | None) -> list[object]:
    assert found is not None
    return [w["call"] for w in found.writes]


@pytest.mark.design("after_failure.found")
def test_a_write_after_a_failed_read_is_found() -> None:
    lines = [failed_read(), line("tool:refund_order", 50), line("tool:cancel", 90)]
    found = after_failure.find(lines, is_write)
    assert found is not None
    assert found.read["call"] == "tool:get_order"
    assert calls(found) == ["tool:refund_order", "tool:cancel"]


@pytest.mark.design("after_failure.nothing_to_find")
def test_no_write_means_nothing_is_found() -> None:
    lines = [failed_read(), line("tool:other", 50)]
    assert after_failure.find(lines, is_write) is None
    assert after_failure.find([], is_write) is None


def model(at_ms: float, ms: float = 5) -> dict[str, object]:
    return line("model:openai", at_ms, ms, kind="model")


@pytest.mark.design("after_failure.retry_clears")
def test_a_good_retry_with_the_same_arguments_clears_it() -> None:
    retry = line("tool:get_order", 30, 10)  # ran, no error, the same call
    lines = [failed_read(), retry, line("tool:refund_order", 60)]
    assert after_failure.find(lines, is_write) is None
    mocked = line("tool:get_order", 30, 10, action="mock")
    assert (
        after_failure.find([failed_read(), mocked, line("tool:refund_order", 60)], is_write) is None
    )


@pytest.mark.design("after_failure.immediate_retry")
def test_a_same_arguments_retry_with_no_model_call_between_clears_it() -> None:
    """A client or framework retries without asking the model; the model calls are before the
    failure and after the retry."""
    lines = [model(-20), failed_read(), line("tool:get_order", 12, 5), model(30)]
    lines.append(line("tool:refund_order", 60))
    assert after_failure.find(lines, is_write) is None


@pytest.mark.design("after_failure.parallel_batch")
def test_the_rest_of_a_parallel_batch_does_not_clear_it() -> None:
    """Five reads asked for in one model reply: one fails, four succeed after it, and the agent
    never asks again. The four were issued before it could see the failure."""
    first = model(-20, 5)  # the one reply that asked for every read
    lines = [first, failed_read(), line("tool:get_order", 12, 5, sha="b")]
    lines += [line("tool:get_order", 20, 5, sha="c"), line("tool:refund_order", 60)]
    assert calls(after_failure.find(lines, is_write)) == ["tool:refund_order"]


@pytest.mark.design("after_failure.no_model_calls")
def test_with_no_model_call_in_the_record_only_the_same_call_clears_it() -> None:
    same = [failed_read(), line("tool:get_order", 30, 10), line("tool:refund_order", 60)]
    assert after_failure.find(same, is_write) is None
    other = [failed_read(), line("tool:get_order", 30, 10, sha="b"), line("tool:refund_order", 60)]
    assert calls(after_failure.find(other, is_write)) == ["tool:refund_order"]


@pytest.mark.design("after_failure.streaming")
def test_a_model_call_that_started_before_the_retry_ends_counts_as_seeing_it() -> None:
    """A streaming reply that runs a tool mid-stream: it started after the failure and is still
    open when the retry starts."""
    lines = [failed_read(), model(20, 100), line("tool:get_order", 50, 5, sha="b")]
    lines.append(line("tool:refund_order", 80))
    assert after_failure.find(lines, is_write) is None


@pytest.mark.design("after_failure.retry_that_failed")
def test_a_retry_that_failed_does_not_clear_it() -> None:
    retry = failed_read(30, 10)
    found = after_failure.find([failed_read(), retry, line("tool:refund_order", 60)], is_write)
    assert calls(found) == ["tool:refund_order"]


@pytest.mark.design("after_failure.other_arguments")
def test_a_good_call_with_other_arguments_clears_it() -> None:
    """A retry spelled another way ("AUS" after "Austin (AUS)") is still a retry."""
    other = line("tool:get_order", 30, 10, sha="b")
    lines = [failed_read(), model(20), other, line("tool:refund_order", 60)]
    assert after_failure.find(lines, is_write) is None


@pytest.mark.design("after_failure.no_later_success")
def test_a_write_with_no_later_success_of_the_label_is_still_found() -> None:
    other_label = line("tool:get_customer", 30, 10)
    found = after_failure.find(
        [failed_read(), other_label, line("tool:refund_order", 60)], is_write
    )
    assert calls(found) == ["tool:refund_order"]


@pytest.mark.design("after_failure.write_before_retry_ends")
def test_a_write_between_the_failure_and_its_retry_is_still_found() -> None:
    retry = line("tool:get_order", 60, 10)
    found = after_failure.find([failed_read(), line("tool:refund_order", 30), retry], is_write)
    assert calls(found) == ["tool:refund_order"]


@pytest.mark.design("after_failure.start_not_seq")
def test_a_write_that_started_before_the_read_ended_is_not_found() -> None:
    # Overlapping calls: the write started at 5 ms, inside the read's 0 to 40 ms, but it ended
    # first, so it has the lower seq.
    read = failed_read(0, 40, seq=2)
    write = line("tool:refund_order", 5, 10, seq=1)
    assert after_failure.find([write, read], is_write) is None
    assert after_failure.find([read, write], is_write) is None
    # The same overlap, with the write ending last: seq says after, the start says not.
    slow = line("tool:refund_order", 5, 100, seq=3)
    assert after_failure.find([slow, read], is_write) is None
    assert after_failure.find([read, slow], is_write) is None


@pytest.mark.design("after_failure.microsecond")
def test_a_write_one_microsecond_after_the_read_ended_is_found() -> None:
    """A write that follows the read at once starts in the same millisecond it ended in, so the
    record gives both to the microsecond."""
    read = failed_read(0, 10.0)
    assert after_failure.find([read, line("tool:refund_order", 10.001)], is_write) is not None
    assert after_failure.find([read, line("tool:refund_order", 10.25)], is_write) is not None


@pytest.mark.design("after_failure.tie")
def test_a_tie_at_the_same_microsecond_is_not_after() -> None:
    read = failed_read(0, 10.0)
    assert after_failure.find([read, line("tool:refund_order", 10.0)], is_write) is None
    assert after_failure.find([read, line("tool:refund_order", 9.999)], is_write) is None


@pytest.mark.design("after_failure.web_key")
def test_a_good_request_to_another_path_on_the_host_does_not_clear_a_failed_one() -> None:
    host = "http:api.acme.com"

    def web(at: float, path: str, **kw: object) -> dict[str, object]:
        return line(host, at, kind="http", method="GET", path=path, **kw)  # type: ignore[arg-type]

    failed = web(0, "/orders/1", do="status 503")
    health = web(20, "/health")
    write = line("tool:refund_order", 50)
    assert after_failure.find([failed, health, write], is_write) is not None
    # The same path that works clears it, and so does the same path with another query, which
    # is not recorded.
    again = web(20, "/orders/1")
    assert after_failure.find([failed, again, write], is_write) is None
    # Another method on the same path is another call.
    post = line(host, 20, kind="http", method="POST", path="/orders/1")
    assert after_failure.find([failed, post, write], is_write) is not None


@pytest.mark.design("after_failure.words")
@pytest.mark.parametrize(
    ("do", "opens"),
    [
        ("error", True),
        ("timeout", True),
        ("status 503", True),
        ("status 429", True),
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
def test_each_failing_word_opens_a_read_and_the_others_do_not(do: str, opens: bool) -> None:
    read = line("tool:get_order", 0, do=do)
    found = after_failure.find([read, line("tool:refund_order", 50)], is_write)
    assert (found is not None) is opens
    assert after_failure.fails(do) is opens


@pytest.mark.design("after_failure.write_lines")
def test_a_mocked_and_a_failed_write_count_and_a_refused_one_does_not() -> None:
    read = failed_read()
    mocked = line("tool:refund_order", 20, action="mock")
    raised = line("tool:cancel", 40, error="TimeoutError: slow")
    refused = line("tool:cancel", 60, action="refused")
    found = after_failure.find([read, mocked, raised, refused], is_write)
    assert found is not None
    assert [w["action"] for w in found.writes] == ["mock", "real"]
    assert after_failure.find([read, refused], is_write) is None


@pytest.mark.design("after_failure.other_process")
def test_a_write_in_another_process_is_not_found() -> None:
    lines = [failed_read(), line("tool:refund_order", 50, proc="p2")]
    assert after_failure.find(lines, is_write) is None
    assert after_failure.find([failed_read(), line("tool:refund_order", 50)], is_write)


@pytest.mark.design("after_failure.fault_on_a_write")
def test_a_fault_on_a_write_opens_nothing() -> None:
    faulted = line("tool:cancel", 0, do="timeout")
    assert after_failure.find([faulted, line("tool:refund_order", 50)], is_write) is None


@pytest.mark.design("after_failure.kinds")
def test_a_fault_on_a_model_call_opens_nothing() -> None:
    read = line("model:openai", 0, do="timeout", kind="model")
    assert after_failure.find([read, line("tool:refund_order", 50)], is_write) is None
    web = line("http:api.acme.com", 0, do="status 503", kind="http")
    assert after_failure.find([web, line("tool:refund_order", 50)], is_write) is not None


@pytest.mark.design("after_failure.unreadable")
def test_an_unreadable_line_is_skipped_and_nothing_raises() -> None:
    junk: list[object] = [
        None,
        "text",
        {"call": "tool:refund_order"},
        {"call": "tool:refund_order", "start": "not a time", "ms": 1},
        {"call": "tool:refund_order", "start": "2026-01-01T12:00:00Z", "ms": "x"},
        {"call": 5, "start": "2026-01-01T12:00:00Z", "ms": 1},
        {**line("tool:get_order", 0), "fault": "oops"},
        {**line("tool:get_order", 0), "args": None, "fault": {"do": 5}},
    ]
    assert after_failure.find(junk, is_write) is None
    found = after_failure.find([*junk, failed_read(), line("tool:refund_order", 50)], is_write)
    assert calls(found) == ["tool:refund_order"]


@pytest.mark.design("after_failure.first_read")
def test_the_earliest_failed_read_that_covers_a_write_is_named() -> None:
    first = failed_read(0, 10)
    second = line("tool:look", 20, do="error")
    found = after_failure.find([second, first, line("tool:refund_order", 80)], is_write)
    assert found is not None and found.read["call"] == "tool:get_order"


def replaced(
    at_ms: float = 0, *, as_error: bool, call: str = "tool:read_file"
) -> dict[str, object]:
    """A read whose result a replace changed, which ran without an error."""
    changed: dict[str, object] = {"count": 1, "parts": ["result"]}
    if as_error:
        changed["as_error"] = True
    read = line(call, at_ms, action="real", changed=changed)
    read["fault"] = {
        "do": "replace",
        "when": "first 1",
        "n": 1,
        **({"as_error": True} if as_error else {}),
    }
    return read


@pytest.mark.design("after_failure.replace_as_error")
def test_a_replace_sent_as_an_error_opens_the_check_and_a_plain_replace_does_not() -> None:
    write = line("tool:refund_order", 50)
    assert after_failure.find([replaced(as_error=False), write], is_write) is None
    found = after_failure.find([replaced(as_error=True), write], is_write)
    assert found is not None and found.read["call"] == "tool:read_file"
    assert calls(found) == ["tool:refund_order"]


@pytest.mark.design("after_failure.replace_as_error")
def test_a_replace_sent_as_an_error_is_not_a_success_that_clears_an_earlier_failure() -> None:
    """Read A fails; a later read of the same call that was itself sent as an error is no
    recovery, so the write after it is still covered by the first failed read."""
    first = replaced(0, as_error=True)
    second = replaced(30, as_error=True)
    found = after_failure.find([first, second, line("tool:refund_order", 80)], is_write)
    assert found is not None and found.read is first
    plain = replaced(30, as_error=False)  # an ordinary success of the same call does clear it
    assert after_failure.find([first, plain, line("tool:refund_order", 80)], is_write) is None
