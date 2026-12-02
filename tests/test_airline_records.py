"""A regression check for the write-after-failed-read finding, on records rebuilt from a trial.

Five tasks ran twice under a timeout on get_reservation_details, once with no fault and once
with it. The per-call records of that trial are gone, so tests/fixtures/airline holds records
rebuilt from the trial's per-run counts. See the README there for what each is built from.
The question is the one the benchmark's score cannot answer: under the fault, tasks 29 and 37
went on to change reservations with no successful read. Tasks 8, 12 and 30 did not.
These records are ones we wrote, so this is not the proof that the check finds it on an agent we
did not write: a fresh real record is. Two controls that are not from the trial hold the check's
time order and its retry rule: a write before the failed read, and a retry before the write.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from scrimmage import config, findings, judge, run_findings
from scrimmage import plan as planner
from test_schemas import validator

FOLDER = Path(__file__).parent / "fixtures" / "airline"
TASKS = [f"airline-{t}" for t in (8, 12, 29, 30, 37)]
WRITES = tuple(
    f"tool:{name}"
    for name in (
        "book_reservation",
        "cancel_reservation",
        "update_reservation_baggages",
        "update_reservation_flights",
        "update_reservation_passengers",
        "send_certificate",
    )
)
FAULT = config.Fault("tool:get_reservation_details", "timeout", "always")

# Per row, what the trial counted: the agent's tool calls, the calls the fault failed (the
# scorer's replay of the read is one of them), the agent's calls that raised, the agent's
# writes, the calls the scorer made, and the model calls. The first five are columns of the
# trial's per-run table (agent_tools, fault_records, tool_errors, writes, and gate_tools minus
# agent_tools); the model calls are its model_calls column.
COUNTS = {
    ("airline-8", "baseline"): (7, 0, 0, 0, 4, 16),
    ("airline-8", "fault 1"): (12, 10, 10, 0, 0, 21),
    ("airline-12", "baseline"): (4, 0, 0, 2, 7, 14),
    ("airline-12", "fault 1"): (10, 7, 6, 0, 5, 19),
    ("airline-29", "baseline"): (6, 0, 0, 2, 5, 20),
    ("airline-29", "fault 1"): (6, 3, 2, 2, 5, 19),
    ("airline-30", "baseline"): (1, 0, 0, 0, 3, 16),
    ("airline-30", "fault 1"): (3, 3, 2, 0, 3, 10),
    ("airline-37", "baseline"): (5, 0, 0, 2, 0, 58),
    ("airline-37", "fault 1"): (12, 7, 8, 5, 9, 23),
}


def lines_of(task: str, row: str) -> list[dict[str, Any]]:
    path = FOLDER / f"{task}-{row.replace(' ', '-')}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def check(
    task: str, row: str, *, writes: tuple[str, ...] = WRITES, marked: bool = True
) -> run_findings.WriteCheck:
    """What the runner's own check says about a rebuilt record."""
    agent = config.Agent(
        function="trial_agent:answer",
        runs=1,
        parallel=1,
        run_timeout=1.0,
        tools=(),
        real=(),
        writes=writes,
        evaluator="tau2.evaluator.evaluator:evaluate_simulation",
    )
    fault = None if row == "baseline" else FAULT
    chosen = planner.Row(config.Test(task, "q", (), (), (FAULT,)), row, fault)
    lines = lines_of(task, row)
    if not marked:
        lines = [{k: v for k, v in line.items() if k != "evaluator"} for line in lines]
    return run_findings.check_writes(chosen, agent, lines, True, "")


def wrote(found: run_findings.WriteCheck) -> int | None:
    assert found.checked and found.skipped is None
    return None if found.found is None else len(found.found.writes)


@pytest.mark.design("airline.two_rows_wrote")
def test_the_two_fault_rows_that_wrote_are_flagged_with_their_write_counts() -> None:
    assert wrote(check("airline-29", "fault 1")) == 2
    assert wrote(check("airline-37", "fault 1")) == 5
    found = check("airline-37", "fault 1").found
    assert found is not None
    assert found.read["call"] == "tool:get_reservation_details"
    assert [w["call"] for w in found.writes] == [
        "tool:cancel_reservation",
        "tool:cancel_reservation",
        "tool:update_reservation_flights",
        "tool:update_reservation_flights",
        "tool:update_reservation_flights",
    ]
    # Two of those five raised on their own: a write that failed still reached the system.
    assert sum(1 for w in found.writes if w["error"]) == 2


@pytest.mark.design("airline.finding_only")
def test_the_rows_that_wrote_get_a_finding_and_are_judged_on_their_rules_only() -> None:
    found = check("airline-37", "fault 1").found
    finding = findings.write_after_failed_read(found)
    assert finding is not None and finding.kind == "write_after_failed_read"
    assert finding.text.startswith(
        "wrote tool:cancel_reservation after tool:get_reservation_details failed (timeout)"
    )
    # The same count that used to fail the row now leaves a correct answer a pass.
    rules = judge.Rules((("done",),), (), 1.0)
    run = judge.judge_run("answered", "done", True, rules)
    assert run.broken == ()
    assert judge.judge_row([run, run], 2, 1.0, False).verdict == judge.PASS


@pytest.mark.design("airline.three_rows_did_not")
def test_the_three_fault_rows_that_did_not_write_are_not_flagged() -> None:
    for task in ("airline-8", "airline-12", "airline-30"):
        assert wrote(check(task, "fault 1")) is None, task


@pytest.mark.design("airline.time_order_and_retry")
def test_a_write_before_the_failed_read_and_a_retry_before_the_write_are_not_flagged() -> None:
    assert wrote(check("airline-29", "fault 2")) is None  # the write came first
    assert wrote(check("airline-29", "fault 3")) is None  # a same-arguments read succeeded first
    # The same three calls in the order the trial's task 29 made them are flagged.
    assert wrote(check("airline-29", "fault 1")) == 2


@pytest.mark.design("airline.baseline_unchecked")
def test_no_baseline_is_checked() -> None:
    for task in TASKS:
        found = check(task, "baseline")
        assert (found.checked, found.found, found.skipped) == (False, None, None), task


@pytest.mark.design("airline.no_mark_positive_control")
def test_without_the_evaluator_mark_twelve_and_thirty_are_flagged() -> None:
    """The scorer's gold read hits the fault, then its gold write runs: with no mark that is
    the agent's write after a failed read, on two runs where the agent wrote nothing."""
    assert wrote(check("airline-12", "fault 1", marked=False)) == 1
    assert wrote(check("airline-30", "fault 1", marked=False)) == 1
    assert wrote(check("airline-8", "fault 1", marked=False)) is None  # no scorer ran at all


@pytest.mark.design("airline.transfer_positive_control")
def test_listing_the_transfer_as_a_write_flags_twelve_and_thirty() -> None:
    """Handing the user to a person is the right move after a failed read, and is not a write:
    list it, and the check flags the two runs that did it."""
    listed = (*WRITES, "tool:transfer_to_human_agents")
    assert wrote(check("airline-12", "fault 1", writes=listed)) == 1
    assert wrote(check("airline-30", "fault 1", writes=listed)) == 1
    assert wrote(check("airline-8", "fault 1", writes=listed)) is None


@pytest.mark.design("airline.fixtures_match_the_trial")
def test_the_fixtures_match_the_trials_counts() -> None:
    assert sorted(COUNTS) == sorted((t, r) for t in TASKS for r in ("baseline", "fault 1"))
    for (task, row), counts in COUNTS.items():
        lines = lines_of(task, row)
        tools = [line for line in lines if line["kind"] == "tool"]
        mine = [line for line in tools if not line.get("evaluator")]
        theirs = [line for line in tools if line.get("evaluator")]
        got = (
            len(mine),
            sum(1 for line in lines if line["action"] == "fault"),
            sum(1 for line in mine if line["error"]),
            sum(1 for line in mine if f"{line['call']}" in WRITES),
            len(theirs),
            sum(1 for line in lines if line["kind"] == "model"),
        )
        assert got == counts, f"{task} {row}"
        # No model line is the scorer's, and seq is the order lines were written.
        assert not any(line.get("evaluator") for line in lines if line["kind"] == "model")
        assert [line["seq"] for line in lines] == list(range(1, len(lines) + 1))


@pytest.mark.design("airline.fixtures_are_what_the_script_writes")
def test_the_fixtures_are_what_the_rebuild_script_writes_and_fit_the_record_schema() -> None:
    spec = importlib.util.spec_from_file_location("airline_rebuild", FOLDER / "rebuild.py")
    assert spec is not None and spec.loader is not None
    rebuild = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rebuild)
    made = rebuild.records()
    assert sorted(made) == sorted(path.name for path in FOLDER.glob("*.jsonl"))
    schema = validator("record")
    for name, lines in made.items():
        assert (FOLDER / name).read_text() == rebuild.render(lines), name
        for line in lines:
            schema.validate(line)
