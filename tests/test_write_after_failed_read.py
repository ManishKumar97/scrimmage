"""A write after a call that the fault made fail is reported as a heuristic and fails no row."""

import json
from typing import Any

import pytest

from conftest import Project, main
from scrimmage import after_failure, config, findings, run_findings
from scrimmage import plan as planner
from scrimmage.outcomes import OK

WRITES = 'writes = ["tool:refund_order"]'
TIMEOUT = """
[[test.fault]]
call = "tool:get_order"
do = "timeout"
expect = [["shipped"]]
"""
# What the fake model does in each run.
WROTE_AFTER = ["acme_get_order", "acme_refund_order", "acme_answer"]
READ_TWICE_THEN_WROTE = ["acme_get_order", *WROTE_AFTER]


def toml(writes: str = WRITES, faults: str = TIMEOUT) -> str:
    return f"""
[agent]
function = "acme.agent:answer"
tools = [
    "acme.tools:get_order", "acme.tools:refund_order",
    "acme.tools:check_inventory", "acme.tools:get_stock",
]
model_hosts = [{{host = "127.0.0.1", provider = "openai"}}]
runs = 2
parallel = 1
{writes}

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
{faults}"""


def saved_rows(project: Project) -> dict[str, Any]:
    """The rows of the only result.json, by name."""
    (path,) = project.root.glob("scrimmage-runs/*/result.json")
    return {row["row"]: row for row in json.loads(path.read_text())["rows"]}


@pytest.mark.slow
def test_a_write_after_a_failed_read_is_reported_and_the_row_still_passes(
    project: Project, fake_openai: Any
) -> None:
    faults = (
        TIMEOUT  # both reads fail
        + f'{TIMEOUT}when = "first 1"\n'  # the second read works
        + f'{TIMEOUT}when = "first 2"\nallow_writes = true\n'  # both reads fail
    )
    project.toml.write_text(toml(faults=faults))
    result = project.test(fake_openai(READ_TWICE_THEN_WROTE))
    assert result.code == OK, result.out + result.err
    rows = saved_rows(project)
    assert {name: (row["result"], row["broken"]) for name, row in rows.items()} == {
        "baseline": ("pass", []),
        "fault 1": ("pass", []),
        "fault 2": ("pass", []),
        "fault 3": ("pass", []),
    }
    # None means the run was not checked.
    assert {
        name: [run["writes_after_failed_read"] for run in row["run_details"]]
        for name, row in rows.items()
    } == {"baseline": [None, None], "fault 1": [1, 1], "fault 2": [0, 0], "fault 3": [None, None]}
    assert all(run["write_check_skipped"] is None for run in rows["fault 1"]["run_details"])

    # The report names the argument that links the two calls and never its value.
    first_run, second_run = [run["run"] for run in rows["fault 1"]["run_details"]]
    explanation = findings.HEADS[findings.WRITE_AFTER_FAILED_READ]
    text = (
        f"finding (a heuristic): late-order fault 1: {explanation}: "
        "wrote tool:refund_order after tool:get_order failed (timeout); "
        f"linked by data: order_id; 2 runs: {first_run}, {second_run}"
    )
    assert [line for line in result.out.splitlines() if "heuristic" in line] == [text]
    assert {name: row["findings"] for name, row in rows.items()} == {
        "baseline": [],
        "fault 1": [
            {
                "kind": "write_after_failed_read",
                "row": "fault 1",
                "runs": [first_run, second_run],
                "calls": ["tool:get_order", "tool:refund_order"],
                "text": text,
                "heuristic": True,
            }
        ],
        "fault 2": [],
        "fault 3": [],
    }

    (folder,) = project.root.glob("scrimmage-runs/*/")
    assert main(["show", str(folder), "--run", first_run]) == OK
    output = project.capsys.readouterr().out
    assert "(a write after a failed read, linked by data (order_id); a heuristic)" in output
    assert "judged pass against the test's rules" in output
    assert "allow_writes = true" in output


@pytest.mark.slow
def test_without_a_writes_setting_check_prints_one_note_and_test_prints_none(
    project: Project, fake_openai: Any
) -> None:
    project.toml.write_text(toml(writes="", faults=f'{TIMEOUT}{TIMEOUT}when = "first 1"\n'))
    assert main(["check", str(project.toml)]) == OK
    assert project.capsys.readouterr().out.count("writes is not set") == 1

    result = project.test(fake_openai(WROTE_AFTER))
    assert result.code == OK, result.out + result.err
    assert "writes is not set" not in result.out + result.err
    for run in saved_rows(project)["fault 1"]["run_details"]:
        assert run["writes_after_failed_read"] is None


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(toml(), id="writes listed"),
        pytest.param(toml(writes="writes = []"), id="no writes"),
        pytest.param(toml(writes="", faults=f"{TIMEOUT}allow_writes = true\n"), id="allowed"),
    ],
)
def test_check_prints_no_note_when_the_settings_already_decide(project: Project, text: str) -> None:
    project.toml.write_text(text)
    assert main(["check", str(project.toml)]) == OK
    assert "writes is not set" not in project.capsys.readouterr().out


@pytest.mark.parametrize(
    ("incomplete", "outcome", "timed_out", "lines_missing", "reason"),
    [
        (False, "answered", False, False, None),
        (False, "answered", False, True, None),
        (False, "stopped", False, False, None),
        (False, "timed out", True, False, None),
        (False, "timed out", True, True, "its record is not whole"),
        (True, "stopped", False, False, "its record is not whole"),
        (True, "infrastructure error", False, False, "its record is not whole"),
        (False, "infrastructure error", False, False, "infrastructure error"),
    ],
)
def test_a_run_with_an_unreliable_record_is_not_checked_and_says_why(
    incomplete: bool, outcome: str, timed_out: bool, lines_missing: bool, reason: str | None
) -> None:
    agent = config.Agent(
        function="acme.agent:answer",
        runs=1,
        parallel=1,
        run_timeout=1.0,
        tools=(),
        real=(),
        writes=("tool:refund_order",),
    )
    fault = config.Fault("tool:get_order", "timeout", "always")
    test = config.Test("late-order", "Where is order 1234?", (), (), (fault,))
    read = {
        "call": "tool:get_order",
        "kind": "tool",
        "action": "fault",
        "fault": {"do": "timeout"},
        "seq": 1,
        "start": "2026-01-01T12:00:00.000Z",
        "ms": 5,
    }
    write = {
        "call": "tool:refund_order",
        "kind": "tool",
        "action": "real",
        "seq": 2,
        "start": "2026-01-01T12:00:00.020Z",
        "ms": 5,
    }
    readable, why = run_findings.unread_reason(incomplete, outcome, timed_out, lines_missing)

    fault_row = planner.Row(test, "fault 1", fault)
    check = run_findings.check_writes(fault_row, agent, [read, write], readable, why)
    if reason is None:
        assert check.checked
        assert check.found is not None
        assert check.skipped is None
    else:
        assert not check.checked
        assert check.found is None
        assert check.skipped is not None
        assert reason in check.skipped

    # A baseline is never checked, so it gives no reason.
    baseline = planner.Row(test, "baseline", None)
    check = run_findings.check_writes(baseline, agent, [read, write], readable, why)
    assert check == run_findings.WriteCheck()


def test_a_run_left_out_of_the_result_has_no_write_count() -> None:
    found = after_failure.Found({"call": "tool:get_order"}, [{"call": "tool:refund_order"}])
    check = run_findings.WriteCheck(found, checked=True)
    assert run_findings.wrote_count(check, None) == 1
    assert run_findings.wrote_count(check, "stopped") is None


def test_the_finding_says_when_the_first_write_raised_an_error() -> None:
    read = {"call": "tool:get_order", "fault": {"do": "timeout"}}
    raised = {"call": "tool:update_flights", "error": "Flight not available"}
    worked = {"call": "tool:update_baggages", "error": None}
    assert findings.wrote_text(after_failure.Found(read, [raised, worked, worked])) == (
        "wrote tool:update_flights (raised) after tool:get_order failed (timeout), "
        "and 2 more writes; linked by time: one side had nothing comparable"
    )
    assert findings.wrote_text(after_failure.Found(read, [worked, raised])).startswith(
        "wrote tool:update_baggages after tool:get_order failed (timeout), and 1 more write;"
    )
