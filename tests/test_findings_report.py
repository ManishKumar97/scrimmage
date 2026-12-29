"""How findings appear in a finished test, in the text, the JSON and each run's record."""

import json
from collections.abc import Callable
from typing import Any

import pytest

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from report_cases import FOLDER, FakeRunner, load, run
from scrimmage import plan, run_findings, runner
from scrimmage.findings import HEADS
from scrimmage.outcomes import OK, ROW_FAILED

AGENT = """
[agent]
function = "acme.agent:answer"
tools = [
    "acme.tools:get_order", "acme.tools:refund_order",
    "acme.tools:check_inventory", "acme.tools:get_stock",
]
model_hosts = [{host = "127.0.0.1", provider = "openai"}]
runs = 2
"""
WRITES = 'writes = ["tool:refund_order"]\n'
READS = 'reads = ["tool:get_order"]\n'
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
FAULT = '[[test.fault]]\ncall = "tool:get_order"\ndo = "timeout"\nexpect = ["shipped"]\n'
FIRST_CALL_ONLY = 'when = "first 1"\n'
UNREAD = "its record is not whole"
GET, STOCK, REFUND = "tool:get_order", "tool:get_stock", "tool:refund_order"


def report_rows(result: Result) -> list[dict[str, Any]]:
    [file] = (result.root / "scrimmage-runs").glob("*/result.json")
    return json.loads(file.read_text())["rows"]


def printed_findings(result: Result) -> list[str]:
    return [line for line in result.out.splitlines() if line.startswith("finding (a heuristic):")]


def find(
    settings: str, lines: list[dict[str, object]], whole: bool = True, left_out: str | None = None
) -> tuple[list[str], frozenset[str] | None, str | None]:
    """Check one run of the last row. Return the finding kinds, the calls made and why not read."""
    config = load(settings)
    row = plan.rows(config)[-1]
    found, called, skipped = run_findings.find_in_run(
        row, config.agent, lines, whole, UNREAD, left_out
    )
    return [finding.kind for finding in found], called, skipped


def record_line(seq: int, call: str, action: str = "real") -> dict[str, object]:
    return {
        "seq": seq,
        "proc": "p1",
        "call": call,
        "kind": "tool",
        "action": action,
        "args": {"sha256": "aa"},
        "start": f"2026-01-01T12:00:0{seq}.000Z",
        "ms": 1,
    }


# Whole tests with a scripted model


@pytest.mark.slow
@pytest.mark.parametrize(
    ("expected_answer", "verdict", "passed", "exit_code"),
    [("shipped", "pass", 2, OK), ("lost", "fail", 0, ROW_FAILED)],
)
def test_a_finding_is_shown_and_never_changes_the_result(
    expected_answer: str,
    verdict: str,
    passed: int,
    exit_code: int,
    project: Project,
    fake_openai: Callable[..., FakeOpenAI],
) -> None:
    """The exact texts also prove that a finding never holds an argument, here the order number."""
    test = TEST.replace('expect = ["shipped"]', f'expect = ["{expected_answer}"]')
    project.toml.write_text(AGENT + WRITES + READS + test)
    result = project.test(fake_openai(["acme_refund_order", "acme_answer"]))
    assert result.code == exit_code, result.out + result.err

    [row] = report_rows(result)
    assert (row["result"], row["passed"], row["judged"]) == (verdict, passed, 2)
    first_run, second_run = (details["run"] for details in row["run_details"])
    text = (
        "finding (a heuristic): late-order baseline: a listed write ran with no successful listed "
        "read before it, in the same process; arguments are not compared: tool:refund_order; "
        f"2 runs: {first_run}, {second_run}"
    )
    assert printed_findings(result) == [text]
    assert row["findings"] == [
        {
            "kind": "write_without_read",
            "row": "baseline",
            "runs": [first_run, second_run],
            "calls": ["tool:refund_order"],
            "text": text,
            "heuristic": True,
        }
    ]

    for lines in result.records():
        [write] = [line for line in lines if line.get("call") == "tool:refund_order"]
        assert lines[-1]["summary"]["findings"] == [  # type: ignore[index]
            {
                "kind": "write_without_read",
                "text": "tool:refund_order ran with no successful read before it; "
                "its arguments are not compared with any read's",
                "heuristic": True,
                "calls": ["tool:refund_order"],
                "evidence": [{"seq": write["seq"], "proc": write["proc"]}],
            }
        ]


@pytest.mark.slow
def test_each_row_shows_its_own_findings(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.toml.write_text(AGENT + TEST + FAULT + FIRST_CALL_ONLY)
    # The baseline only reads the order. When the first read fails, the agent also refunds it.
    read_or_refund = "acme_get_order|acme_refund_order"
    result = project.test(
        fake_openai(["acme_get_order", read_or_refund, *["acme_get_order"] * 3, "acme_answer"])
    )
    assert result.code == OK, result.out + result.err

    baseline, fault = report_rows(result)
    assert [(found["kind"], found["calls"]) for found in baseline["findings"]] == [
        ("repeated_call", ["tool:get_order"])
    ]
    assert [(found["kind"], found["calls"]) for found in fault["findings"]] == [
        ("retry_past_schedule", ["tool:get_order"]),
        ("new_call", ["tool:refund_order"]),
    ]
    lines = [
        f"finding (a heuristic): late-order {row['row']}: {HEADS[found['kind']]}: "
        f"{found['calls'][0]}; 2 runs: {', '.join(found['runs'])}"
        for row in (baseline, fault)
        for found in row["findings"]
    ]
    assert printed_findings(result) == lines
    assert [found["text"] for found in baseline["findings"] + fault["findings"]] == lines

    texts = {
        (lines[-1]["row"], found["text"])
        for lines in result.records()
        for found in lines[-1]["summary"]["findings"]  # type: ignore[index]
    }
    assert texts == {
        ("baseline", "tool:get_order was called 5 times with the same arguments"),
        (
            "fault 1",
            "tool:get_order was called 2 more times with the same arguments after "
            "the fault stopped failing it and a call had succeeded",
        ),
    }


# Which runs are checked, and for what


@pytest.mark.parametrize(
    ("lists", "calls", "kinds"),
    [
        pytest.param(WRITES + READS, [REFUND], ["write_without_read"], id="both lists"),
        pytest.param(WRITES + READS, [GET, REFUND], [], id="a read came first"),
        pytest.param(WRITES, [REFUND], [], id="only writes"),
        pytest.param(READS, [REFUND], [], id="only reads"),
    ],
)
def test_a_write_is_a_finding_when_no_listed_read_came_first(
    lists: str, calls: list[str], kinds: list[str]
) -> None:
    lines = [record_line(seq, call) for seq, call in enumerate(calls, start=1)]
    assert find(AGENT + lists + TEST, lines) == (kinds, set(calls), None)


def test_a_retry_loop_is_not_also_told_as_a_repeated_call() -> None:
    lines = [record_line(seq, GET, "fault") for seq in range(1, 5)]
    kinds, _, _ = find(AGENT + TEST + FAULT, lines)
    assert kinds == ["retry_past_schedule"]


def test_a_run_with_an_incomplete_record_is_not_checked_and_a_note_says_so() -> None:
    settings = AGENT + WRITES + READS + TEST
    lines = [record_line(1, REFUND)]
    assert find(settings, lines, whole=False) == ([], None, UNREAD)

    config = load(settings)
    [baseline] = plan.rows(config)
    results = [run(baseline, 0, findings_skipped=UNREAD), run(baseline, 1)]
    report = runner.build_report(config, results, FOLDER, FakeRunner())  # type: ignore[arg-type]
    assert [text for _, text in report.messages if "not checked for findings" in text] == [
        "late-order baseline: run-baseline-0: not checked for findings, as its record is not "
        "whole; this says nothing about whether the agent made one"
    ]


def test_a_run_left_out_of_the_result_is_not_checked() -> None:
    lines = [record_line(1, REFUND)]
    assert find(AGENT + WRITES + READS + TEST, lines, left_out="stopped") == ([], None, None)


@pytest.mark.parametrize(
    ("baseline_runs", "new_calls"),
    [
        pytest.param([({GET}, None), ({STOCK}, None)], [REFUND], id="both read"),
        pytest.param([({GET}, None), (None, None)], [STOCK, REFUND], id="one left out"),
        pytest.param([({GET}, None), (None, UNREAD)], [], id="one incomplete"),
        pytest.param([(None, None), (None, None)], [], id="none read"),
    ],
)
def test_a_call_is_new_when_no_baseline_run_made_it(
    baseline_runs: list[tuple[set[str] | None, str | None]], new_calls: list[str]
) -> None:
    config = load(AGENT + TEST + FAULT)
    baseline, fault = plan.rows(config)
    results = [
        run(baseline, number, called=called, findings_skipped=skipped)
        for number, (called, skipped) in enumerate(baseline_runs)
    ]
    results.append(run(fault, 0, called={GET, STOCK, REFUND}))
    _, fault_report = run_findings.row_reports(config, results)
    assert [call for found in fault_report.found for call in found.calls] == new_calls
