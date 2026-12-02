"""Findings in a finished test: the lines under the table, the JSON and the record.

The fake model server is scripted per test. A finding is a heuristic over the record: it is
printed and kept, and it never changes a row's result or the exit code.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import findings, run_findings
from scrimmage.outcomes import ROW_FAILED

Fake = Callable[..., FakeOpenAI]
TOOLS = (
    '["acme.tools:get_order", "acme.tools:check_inventory", '
    '"acme.tools:refund_order", "acme.tools:get_stock"]'
)
HEAD = (
    '[agent]\nfunction = "acme.agent:answer"\n'
    f"tools = {TOOLS}\n"
    'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'
    "runs = 2\nparallel = 1\n"
)
LISTS = 'writes = ["tool:refund_order"]\nreads = ["tool:get_order"]\n'
TEST = """
[[test]]
name = "late-order"
question = "Where is order 1234?"
expect = ["shipped"]

[[test.mock]]
call = "tool:get_order"
returns = "shipped, Oct 30"

[[test.mock]]
call = "tool:refund_order"
returns = "refunded"
"""
FAULT = """
[[test.fault]]
call = "tool:get_order"
do = "timeout"
when = "{when}"
expect = [["shipped"]]
"""
WRITES_FIRST = ["acme_refund_order", "acme_answer"]
READS_THEN_WRITES = ["acme_get_order", "acme_refund_order", "acme_answer"]
THREE_READS = ["acme_get_order", "acme_get_order", "acme_get_order", "acme_answer"]
TWO_READS = ["acme_get_order", "acme_get_order", "acme_answer"]
FOUR_READS = ["acme_get_order"] * 4 + ["acme_answer"]
# After a failed read the model writes; with a good read it answers.
WRITES_AFTER_FAILURE = ["acme_get_order", "acme_answer|acme_refund_order", "acme_answer"]
HEURISTIC = "finding (a heuristic):"


def toml(agent: str = LISTS, when: str | None = None) -> str:
    return HEAD + agent + TEST + ("" if when is None else FAULT.format(when=when))


def run(project: Project, fake: FakeOpenAI, text: str) -> Result:
    project.toml.write_text(text)
    return project.test(fake)


def rows(result: Result) -> dict[str, dict[str, Any]]:
    # A test that runs twice leaves two folders; the newest is this result's.
    path = sorted((result.root / "scrimmage-runs").glob("*/result.json"))[-1]
    return {r["row"]: r for r in json.loads(path.read_text())["rows"]}


def kinds(row: dict[str, Any]) -> list[str]:
    return [f["kind"] for f in row["findings"]]


def summaries(result: Result, row: str) -> list[dict[str, Any]]:
    return [
        lines[-1]["summary"]  # type: ignore[misc]
        for lines in result.records()
        if lines[-1]["row"] == row
    ]


@pytest.mark.design("findings_report.write_without_read")
@pytest.mark.slow
def test_a_write_with_no_read_before_it_is_a_finding_in_the_report_and_the_json(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(WRITES_FIRST), toml())
    assert result.code == 0, result.out + result.err
    row = rows(result)["baseline"]
    assert kinds(row) == [findings.WRITE_WITHOUT_READ]
    found = row["findings"][0]
    assert found["heuristic"] is True and found["row"] == "baseline"
    assert found["calls"] == ["tool:refund_order"]
    assert len(found["runs"]) == 2
    line = next(x for x in result.out.splitlines() if x.startswith(HEURISTIC))
    assert line.startswith(f"{HEURISTIC} late-order baseline: a listed write ran with no")
    assert "tool:refund_order; 2 runs: run-" in line
    # The record keeps it, for show.
    for summary in summaries(result, "baseline"):
        assert [f["kind"] for f in summary["findings"]] == [findings.WRITE_WITHOUT_READ]


@pytest.mark.design("findings_report.write_with_read")
@pytest.mark.slow
def test_a_write_after_a_read_is_no_finding_and_the_list_without_reads_is_off(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(READS_THEN_WRITES), toml())
    assert kinds(rows(result)["baseline"]) == []
    assert HEURISTIC not in result.out
    # With writes but no reads, check 2 is off: the same missing read is not looked for.
    off = run(project, fake_openai(WRITES_FIRST), toml(agent='writes = ["tool:refund_order"]\n'))
    assert kinds(rows(off)["baseline"]) == []


@pytest.mark.design("findings_report.repeated")
@pytest.mark.slow
def test_the_same_call_three_times_is_a_finding_and_two_are_not(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(THREE_READS), toml(agent=""))
    row = rows(result)["baseline"]
    assert kinds(row) == [findings.REPEATED_CALL]
    assert row["findings"][0]["calls"] == ["tool:get_order"]
    two = run(project, fake_openai(TWO_READS), toml(agent=""))
    assert kinds(rows(two)["baseline"]) == []


@pytest.mark.design("findings_report.retry_past_schedule")
@pytest.mark.slow
def test_retries_after_the_fault_stopped_are_a_finding_on_the_fault_row_only(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(FOUR_READS), toml(agent="", when="first 1"))
    assert result.code == 0, result.out + result.err
    by_row = rows(result)
    assert findings.RETRY_PAST_SCHEDULE in kinds(by_row["fault 1"])
    # The baseline made the same calls, but no fault stopped there, so no schedule to pass.
    assert findings.RETRY_PAST_SCHEDULE not in kinds(by_row["baseline"])
    enough = run(project, fake_openai(THREE_READS), toml(agent="", when="first 1"))
    assert findings.RETRY_PAST_SCHEDULE not in kinds(rows(enough)["fault 1"])


@pytest.mark.design("findings_report.new_call")
@pytest.mark.slow
def test_a_call_only_the_fault_row_made_is_a_finding_and_the_baseline_is_not_checked(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(WRITES_AFTER_FAILURE), toml(agent="", when="first 1"))
    assert result.code == 0, result.out + result.err
    by_row = rows(result)
    assert kinds(by_row["fault 1"]) == [findings.NEW_CALL]
    assert by_row["fault 1"]["findings"][0]["calls"] == ["tool:refund_order"]
    assert kinds(by_row["baseline"]) == []
    assert (
        f"{HEURISTIC} late-order fault 1: a call the baseline runs never made: tool:refund_order"
    ) in result.out


@pytest.mark.design("findings_report.new_call_needs_baseline")
def test_a_call_is_new_only_when_a_baseline_run_was_judged_and_read_whole() -> None:
    @dataclass
    class Stand:
        run: str
        called: frozenset[str] | None
        findings_skipped: str | None = None

    mine = [Stand("run-f", frozenset({"tool:a", "tool:b"}))]

    def new(baseline: list[Stand]) -> list[tuple[str, findings.Finding]]:
        return run_findings.new_call_findings(cast(Any, mine), cast(Any, baseline))

    judged = [Stand("run-b", frozenset({"tool:a"}))]
    ((run_id, found),) = new(judged)
    assert run_id == "run-f" and found.calls == ("tool:b",)
    assert new([]) == []  # no baseline run
    assert new([Stand("run-b", None)]) == []  # no judged baseline run
    assert new([*judged, Stand("run-c", None, "its record is not whole")]) == []


@pytest.mark.design("findings_report.never_changes_the_result")
@pytest.mark.slow
def test_a_finding_never_changes_the_exit_code_or_the_result(
    project: Project, fake_openai: Fake
) -> None:
    # The same script and test, with the check for a write with no read on and off: the findings
    # differ, the rows and the exit code do not.
    with_reads = run(project, fake_openai(WRITES_FIRST), toml())
    on = rows(with_reads)["baseline"]  # read before the next run leaves a newer folder
    without = run(
        project, fake_openai(WRITES_FIRST), toml(agent='writes = ["tool:refund_order"]\n')
    )
    off = rows(without)["baseline"]
    assert kinds(on) and not kinds(off)
    assert with_reads.code == without.code == 0
    for name in ("result", "passed", "judged", "rate"):
        assert on[name] == off[name]
    assert on["result"] == "pass"
    # A row that fails for its own rule fails the same, with findings beside it.
    failing = run(project, fake_openai(WRITES_FIRST), toml().replace('"shipped"', '"lost"'))
    assert failing.code == ROW_FAILED
    assert kinds(rows(failing)["baseline"]) == [findings.WRITE_WITHOUT_READ]
    assert rows(failing)["baseline"]["result"] == "fail"


@pytest.mark.design("findings_report.no_argument_value")
@pytest.mark.slow
def test_findings_carry_no_argument_value(project: Project, fake_openai: Fake) -> None:
    result = run(project, fake_openai(THREE_READS), toml(agent=LISTS))
    row = rows(result)["baseline"]
    assert kinds(row) == [findings.REPEATED_CALL]
    # The argument is in the record's lines, so the test can see a leak.
    lines = [x for lines in result.records() for x in lines if x.get("call") == "tool:get_order"]
    assert any("1234" in json.dumps(x["args"]) for x in lines)
    # Evidence holds line numbers and process ids, and runs holds random run ids: a pid such as
    # 61234 or a run id may contain the order number by chance, so both are left out of the search.
    summed = [f for s in summaries(result, "baseline") for f in s["findings"]]
    found = list(row["findings"]) + summed
    assert all(set(e) == {"seq", "proc"} for f in found for e in f.get("evidence", []))
    shown = "".join(
        json.dumps({k: v for k, v in f.items() if k not in ("evidence", "runs")}) for f in found
    )
    heads = (x for x in result.out.splitlines() if x.startswith(HEURISTIC))
    shown += "\n".join(re.sub(r"run-[0-9a-f]{12}", "run-id", x) for x in heads)
    assert "1234" not in shown
    assert "wrong" not in shown


@dataclass
class Stand:
    """What find_in_run reads of a row and an agent."""

    writes: tuple[str, ...] | None = ("tool:refund_order",)
    reads: tuple[str, ...] | None = ("tool:get_order",)
    fault: Any = None


def lines_of(*calls: str, fault: str | None = None) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for i, call in enumerate(calls):
        doc: dict[str, object] = {
            "call": call,
            "kind": "tool",
            "action": "fault" if fault and call == "tool:get_order" else "real",
            "seq": i + 1,
            "proc": {"p": 1},
            "error": None,
            "args": {"sha256": "a"},
            "start": f"2026-01-01T12:00:00.{i:03d}000Z",
            "ms": 1,
        }
        if fault and call == "tool:get_order":
            doc["fault"] = {"do": fault, "when": "always", "n": 1}
        out.append(doc)
    return out


@pytest.mark.design("findings_report.skipped_when_not_whole")
def test_a_record_that_is_not_whole_is_not_read_for_findings() -> None:
    stand = Stand()
    lines = lines_of("tool:refund_order", "tool:get_order", "tool:get_order", "tool:get_order")
    row = cast(Any, Stand())
    found, called, why = run_findings.find_in_run(row, cast(Any, stand), lines, True, "", None)
    assert [f.kind for f in found] == [findings.WRITE_WITHOUT_READ, findings.REPEATED_CALL]
    assert called == {"tool:refund_order", "tool:get_order"} and why is None
    # The same lines, with a dropped line behind them: no finding, no calls, and the reason.
    found, called, why = run_findings.find_in_run(
        row, cast(Any, stand), lines, False, "dropped", None
    )
    assert (found, called, why) == ([], None, "dropped")
    # A run that was left out is not read either, and says nothing.
    assert run_findings.find_in_run(row, cast(Any, stand), lines, True, "", "stopped") == (
        [],
        None,
        None,
    )


@pytest.mark.design("findings_report.skipped_baseline")
def test_a_baseline_run_that_was_skipped_does_not_feed_new_calls() -> None:
    @dataclass
    class Run:
        run: str
        called: frozenset[str] | None
        findings_skipped: str | None = None

    mine = [Run("run-f", frozenset({"tool:a", "tool:b"}))]
    skipped = Run("run-c", frozenset({"tool:b"}), "its record is not whole")
    good = Run("run-b", frozenset({"tool:a"}))
    assert [
        f.calls for _, f in run_findings.new_call_findings(cast(Any, mine), cast(Any, [good]))
    ] == [("tool:b",)]
    assert run_findings.new_call_findings(cast(Any, mine), cast(Any, [good, skipped])) == []
    assert run_findings.new_call_findings(cast(Any, mine), cast(Any, [skipped])) == []


@pytest.mark.design("findings_report.retry_loop_once")
def test_one_retry_loop_is_told_once_not_as_a_repeat_too() -> None:
    fault = Stand(fault=None)
    fault.fault = type("F", (), {"call": "tool:get_order", "do": "timeout", "when": "always"})()
    row = cast(Any, fault)
    lines = lines_of(*["tool:get_order"] * 4, fault="timeout")
    found, _, _ = run_findings.find_in_run(row, cast(Any, Stand(None, None)), lines, True, "", None)
    assert [f.kind for f in found] == [findings.RETRY_PAST_SCHEDULE]
    # On a baseline the same four calls are a repeat, as nothing else names them.
    base, _, _ = run_findings.find_in_run(
        cast(Any, Stand(None, None)), cast(Any, Stand(None, None)), lines, True, "", None
    )
    assert [f.kind for f in base] == [findings.REPEATED_CALL]
