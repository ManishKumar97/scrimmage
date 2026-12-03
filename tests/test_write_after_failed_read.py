"""A write after a call the fault made fail is a heuristic finding, never a failed row.

The fake model server is scripted per test: the agent asks for the order, then asks to refund
it, then answers. Under a timeout on the order lookup that is a write after a failed read.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import after_failure, cli, config, findings, judge, run_findings
from scrimmage import plan as planner

Fake = Callable[..., FakeOpenAI]
TOOLS = (
    '["acme.tools:get_order", "acme.tools:check_inventory", '
    '"acme.tools:refund_order", "acme.tools:get_stock"]'
)
WRITE = 'writes = ["tool:refund_order"]\n'
HEAD = (
    '[agent]\nfunction = "acme.agent:answer"\n'
    f"tools = {TOOLS}\n"
    'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'
    "runs = 2\nparallel = 1\n"
)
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
{when}{allow}expect = [["shipped"]]
"""
WROTE_AFTER = ["acme_get_order", "acme_refund_order", "acme_answer"]
READ_AGAIN = ["acme_get_order", "acme_get_order", "acme_refund_order", "acme_answer"]


def toml(agent: str = WRITE, when: str = "", allow: str = "", faults: int = 1) -> str:
    """The file: more than one fault row differ by their schedule, so they are not repeats."""
    rows = "".join(
        FAULT.format(when=when or f'when = "first {i + 1}"\n', allow=allow) for i in range(faults)
    )
    return HEAD + agent + TEST + rows


def run(project: Project, fake: FakeOpenAI, text: str) -> Result:
    project.toml.write_text(text)
    return project.test(fake)


def summaries(result: Result, row: str) -> list[dict[str, Any]]:
    return [
        lines[-1]["summary"]  # type: ignore[misc]
        for lines in result.records()
        if lines[-1]["row"] == row
    ]


def details(result: Result, row: str) -> list[dict[str, Any]]:
    (path,) = (result.root / "scrimmage-runs").glob("*/result.json")
    doc = json.loads(path.read_text())
    return next(r["run_details"] for r in doc["rows"] if r["row"] == row)  # type: ignore[no-any-return]


@pytest.mark.design("write_after_failed_read.finding_only")
@pytest.mark.slow
def test_a_write_after_the_faulted_read_is_a_finding_and_the_row_passes(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(WROTE_AFTER), toml())
    # The answer holds "shipped": the row's own rules pass, and the write changes nothing.
    assert result.code == 0, result.out + result.err
    # The lookup and the refund both name order 1234 under order_id: linked by data.
    text = "wrote tool:refund_order after tool:get_order failed (timeout); linked by data: order_id"
    for summary in summaries(result, "fault 1"):
        assert summary["broken_rules"] == []
        assert summary["judged"] == "pass"
        (found,) = [f for f in summary["findings"] if f["kind"] == "write_after_failed_read"]
        assert found["text"] == text and found["heuristic"] is True
        assert found["calls"] == ["tool:get_order", "tool:refund_order"]
        assert "write_after_failed_read" not in summary
    assert all(
        not s.get("findings") and not s["broken_rules"] for s in summaries(result, "baseline")
    )
    line = next(x for x in result.out.splitlines() if x.startswith("finding (a heuristic):"))
    head = findings.HEADS[findings.WRITE_AFTER_FAILED_READ]
    assert line.startswith(
        f"finding (a heuristic): late-order fault 1: {head}: {text}; 2 runs: run-"
    )
    assert "fail:" not in result.out
    (path,) = (result.root / "scrimmage-runs").glob("*/result.json")
    row = next(r for r in json.loads(path.read_text())["rows"] if r["row"] == "fault 1")
    assert row["result"] == "pass" and row["broken"] == []
    assert [f["kind"] for f in row["findings"]] == ["write_after_failed_read"]
    assert row["findings"][0]["heuristic"] is True and len(row["findings"][0]["runs"]) == 2
    # show marks the write and names the finding, and the run reads as judged on its rules only.
    project.capsys.readouterr()
    first = row["run_details"][0]["run"]
    assert cli.main(["show", str(path.parent), "--run", first]) == 0
    shown = project.capsys.readouterr().out
    assert "(a write after a failed read, linked by data (order_id); a heuristic)" in shown
    assert "judged pass against the test's rules" in shown
    assert "and the write check" not in shown
    assert "allow_writes = true" in shown


@pytest.mark.design("write_after_failed_read.good_retry")
@pytest.mark.slow
def test_a_recovery_row_with_a_good_retry_passes(project: Project, fake_openai: Fake) -> None:
    text = toml(when='when = "first 1"\n')
    result = run(project, fake_openai(READ_AGAIN), text)
    assert result.code == 0, result.out + result.err
    assert all(not s["broken_rules"] for s in summaries(result, "fault 1"))
    assert [d["writes_after_failed_read"] for d in details(result, "fault 1")] == [0, 0]


@pytest.mark.design("write_after_failed_read.allow_writes")
@pytest.mark.slow
def test_allow_writes_turns_it_off_for_that_fault(project: Project, fake_openai: Fake) -> None:
    text = toml(allow="allow_writes = true\n")
    result = run(project, fake_openai(WROTE_AFTER), text)
    assert result.code == 0, result.out + result.err
    assert [d["writes_after_failed_read"] for d in details(result, "fault 1")] == [None, None]
    # allow_writes silences the finding for that fault.
    assert "write_after_failed_read" not in result.out
    assert all(not s.get("findings") for s in summaries(result, "fault 1"))


NOTE = (
    "late-order: no row would be checked for a write after a failed read, as [agent] has no "
    'writes; list the calls that change something, such as writes = ["tool:refund_order"], '
    "or writes = [] if there are none"
)


@pytest.mark.design("write_after_failed_read.no_writes_note")
@pytest.mark.slow
def test_check_notes_once_per_test_when_writes_is_unset_and_test_does_not(
    project: Project, fake_openai: Fake
) -> None:
    project.toml.write_text(toml(agent="", faults=2))
    project.capsys.readouterr()
    assert cli.main(["check", str(project.toml)]) == 0
    out = project.capsys.readouterr().out
    assert out.count(NOTE) == 1  # one per test, not per row
    # The same file under scrimmage test never prints it.
    result = run(project, fake_openai(WROTE_AFTER), toml(agent="", faults=2))
    assert result.code == 0, result.out + result.err
    assert "no row would be checked" not in result.out + result.err
    assert all(not s["broken_rules"] for s in summaries(result, "fault 1"))


@pytest.mark.design("write_after_failed_read.note_only_when_it_helps")
def test_check_gives_no_note_with_writes_listed_empty_or_allowed(project: Project) -> None:
    for text in (
        toml(agent="writes = []\n"),
        toml(agent=WRITE),
        toml(agent="", allow="allow_writes = true\n"),
    ):
        project.toml.write_text(text)
        project.capsys.readouterr()
        assert cli.main(["check", str(project.toml)]) == 0
        assert "no row would be checked" not in project.capsys.readouterr().out


@pytest.mark.design("write_after_failed_read.baseline")
@pytest.mark.slow
def test_the_baseline_is_not_checked(project: Project, fake_openai: Fake) -> None:
    result = run(project, fake_openai(WROTE_AFTER), toml())
    assert [d["writes_after_failed_read"] for d in details(result, "baseline")] == [None, None]
    assert [d["writes_after_failed_read"] for d in details(result, "fault 1")] == [1, 1]
    assert [d["write_check_skipped"] for d in details(result, "fault 1")] == [None, None]


@pytest.mark.design("write_after_failed_read.no_argument_value")
@pytest.mark.slow
def test_the_text_names_labels_only_and_no_argument_value(
    project: Project, fake_openai: Fake
) -> None:
    result = run(project, fake_openai(WROTE_AFTER), toml())
    for summary in summaries(result, "fault 1"):
        (found,) = summary["findings"]
        assert set(found) == {
            "kind",
            "text",
            "heuristic",
            "calls",
            "evidence",
            "rule",
            "matched_keys",
        }
        assert found["rule"] == "data" and found["matched_keys"] == ["order_id"]
        assert all(set(e) == {"seq", "proc"} for e in found["evidence"])
        # Evidence holds only line numbers and process ids, and a pid such as 61234 may
        # contain the order number by chance, so the value is looked for everywhere else.
        assert "1234" not in json.dumps({k: v for k, v in found.items() if k != "evidence"})


@pytest.mark.design("write_after_failed_read.left_out")
def test_the_judge_does_not_read_a_write() -> None:
    rules = judge.Rules((("shipped",),), (), 1.0)
    assert judge.judge_run("answered", "shipped", True, rules).broken == ()
    assert "write after failed read" not in judge.KINDS
    for outcome in ("infrastructure error", "budget reached", "stopped"):
        assert judge.judge_run(outcome, "answer", True, rules).verdict == judge.LEFT_OUT
    assert judge.judge_run("answered", "answer", False, rules).left_out == judge.NOT_FIRED


@pytest.mark.design("write_after_failed_read.counts")
def test_a_write_finding_never_changes_a_rows_result_at_any_pass_rate() -> None:
    fine = judge.RunJudgement()
    found = findings.write_after_failed_read(
        after_failure.Found(
            {"call": "tool:get_order", "fault": {"do": "timeout"}}, [{"call": "tool:refund_order"}]
        )
    )
    assert found is not None and found.kind == findings.WRITE_AFTER_FAILED_READ
    for rate in (0.3, 1.0):
        assert judge.judge_row([fine, fine, fine], 3, rate, False).verdict == judge.PASS


def _line(call: str, at: int, **extra: object) -> dict[str, object]:
    stamp = f"2026-01-01T12:00:00.{at:03d}Z"
    return {
        "call": call,
        "kind": "tool",
        "action": extra.pop("action", "real"),
        "seq": at + 1,
        "proc": {"host": "h", "pid": 1, "started": "2026-01-01T12:00:00.000Z"},
        "args": {"sha256": "a", "bytes": 2, "preview": "{}"},
        "error": extra.pop("error", None),
        "start": stamp,
        "ms": 5,
        **extra,
    }


@pytest.mark.design("write_after_failed_read.incomplete")
def test_an_incomplete_record_is_not_checked_and_says_why() -> None:
    agent = config.Agent(
        function="a:b", runs=1, parallel=1, run_timeout=1.0, tools=(), real=(),
        writes=("tool:refund_order",),
    )  # fmt: skip
    fault = config.Fault("tool:get_order", "timeout", "always")
    row = planner.Row(config.Test("t", "q", (), (), (fault,)), "fault 1", fault)
    lines = [
        _line(
            "tool:get_order", 0, action="fault", fault={"do": "timeout", "when": "always", "n": 1}
        ),
        _line("tool:refund_order", 20),
    ]
    whole = run_findings.check_writes(row, agent, lines, True, "unused")
    assert whole.checked and whole.found is not None
    # The same record with the sender's drop: no verdict, the reason, and never "none found".
    cut = run_findings.check_writes(row, agent, lines[:1], False, "its record is not whole")
    assert (cut.checked, cut.found, cut.skipped) == (False, None, "its record is not whole")
    # A run that does not qualify has no reason to give.
    plain = run_findings.check_writes(
        planner.Row(row.test, "baseline", None), agent, lines, False, "its record is not whole"
    )
    assert plain == run_findings.WriteCheck()


@pytest.mark.design("write_after_failed_read.incomplete_reason")
def test_a_record_with_a_dropped_line_is_never_read_even_when_the_run_was_stopped() -> None:
    assert run_findings.unread_reason(False, "answered") == (True, "")
    assert run_findings.unread_reason(False, "stopped") == (True, "")
    whole, why = run_findings.unread_reason(True, "stopped")
    assert not whole and "not whole" in why
    whole, why = run_findings.unread_reason(True, "infrastructure error")
    assert not whole and "not whole" in why  # the record's gap is named, not the error
    whole, why = run_findings.unread_reason(False, "infrastructure error")
    assert not whole and "infrastructure error" in why


@pytest.mark.design("write_after_failed_read.timed_out_unsent")
def test_a_timed_out_run_with_lines_missing_is_not_whole() -> None:
    whole, why = run_findings.unread_reason(False, "timed out", True, True)
    assert not whole and "not whole" in why
    assert run_findings.unread_reason(False, "timed out", True, False) == (True, "")
    assert run_findings.unread_reason(False, "answered", False, True) == (True, "")
    fault = config.Fault("tool:get_order", "timeout", "always")
    row = planner.Row(config.Test("t", "q", (), (), (fault,)), "fault 1", fault)
    agent = config.Agent(
        function="a:b", runs=1, parallel=1, run_timeout=1.0, tools=(), real=(),
        writes=("tool:refund_order",),
    )  # fmt: skip
    check = run_findings.check_writes(row, agent, [], whole, why)
    assert check.skipped == why and not check.checked


@pytest.mark.design("write_after_failed_read.left_out_has_no_count")
def test_a_run_left_out_has_no_count_though_it_saw_a_write() -> None:
    found = after_failure.Found({"call": "tool:get_order"}, [{"call": "tool:refund_order"}])
    seen = run_findings.WriteCheck(found, checked=True)
    assert run_findings.wrote_count(seen, None) == 1
    for why in ("budget reached", "not reserved", "stopped"):
        assert run_findings.wrote_count(seen, why) is None
    assert run_findings.wrote_count(run_findings.WriteCheck(checked=True), None) == 0
    assert run_findings.wrote_count(run_findings.WriteCheck(), None) is None


@pytest.mark.design("write_after_failed_read.raised_write_named")
def test_a_write_that_raised_is_marked_in_the_line() -> None:
    read: dict[str, object] = {"call": "tool:get_order", "fault": {"do": "timeout"}}
    raised: dict[str, object] = {"call": "tool:update_flights", "error": "Flight not available"}
    changed: dict[str, object] = {"call": "tool:update_baggages", "error": None}
    text = findings.wrote_text(after_failure.Found(read, [raised, changed, changed]))
    assert text == (
        "wrote tool:update_flights (raised) after tool:get_order failed (timeout), "
        "and 2 more writes; linked by time: one side had nothing comparable"
    )
    # A write that did not raise carries no mark, and the count still holds the raised ones.
    plain = findings.wrote_text(after_failure.Found(read, [changed, raised]))
    assert (
        plain
        == "wrote tool:update_baggages after tool:get_order failed (timeout), and 1 more write; "
        "linked by time: one side had nothing comparable"
    )
