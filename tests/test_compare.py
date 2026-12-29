"""Comparing two finished tests with --compare."""

import json
import os
import signal
from pathlib import Path
from typing import Any

import pytest

from conftest import Project
from report_cases import AGENT, BAD, FAULT, GOOD, SORRY, TEST, run
from scrimmage import cli, compare, config
from scrimmage import plan as planner
from scrimmage.runner import Runner, RunResult
from show_cases import faulted_run, real_id, write_folder

pytestmark = pytest.mark.usefixtures("signals_kept")

Doc = dict[str, Any]
# Two rows of ten runs, a baseline and a fault. The baseline passes when half its runs pass.
SETTINGS = (
    AGENT.replace("runs     = 3", "runs     = 10")
    + TEST.replace('forbid   = ["refunded"]', 'forbid   = ["refunded"]\npass_rate = 0.5')
    + FAULT
)
NOT_FINISHED = "the test did not finish, so it has no result to compare"


def make_fault(call: str = "tool:get_order", **rules: object) -> Doc:
    return {"call": call, "do": "timeout", "when": "always", **rules}


def make_row(passed: int, judged: int, fault: Doc | None = None, **fields: object) -> Doc:
    """The fields of a result's row that a comparison reads."""
    return {
        "test": "order-status",
        "row": "baseline" if fault is None else "fault 1",
        "fault": fault,
        "passed": passed,
        "judged": judged,
        "result": "pass" if passed == judged else "fail",
        "test_sha256": "same",
        "test_sha256_v": 1,
        **fields,
    }


def make_result(*rows: Doc) -> Doc:
    return {"v": 1, "scrimmage": "0.3.9", "command": "test", "rows": list(rows)}


def compare_rows(earlier: list[Doc], later: list[Doc]) -> list[Doc]:
    return compare.rows(make_result(*earlier), make_result(*later))


def comparison_text(compared: list[Doc]) -> list[str]:
    return compare.text(compare.document("runs/old", make_result(), compared))


def run_json(capsys: pytest.CaptureFixture[str], *arguments: object) -> tuple[int, Doc]:
    """Run a scrimmage command with --json and return its exit code and its document."""
    capsys.readouterr()
    code = cli.main([*map(str, arguments), "--json"])
    return code, json.loads(capsys.readouterr().out)


def record_folders(project: Project) -> set[Path]:
    return {path for path in (project.root / "scrimmage-runs").iterdir() if path.is_dir()}


def set_answers(
    project: Project, monkeypatch: pytest.MonkeyPatch, baseline_passes: int, fault_passes: int
) -> None:
    """Replace the agent, so that this many of the ten runs of each row pass."""
    project.toml.write_text(SETTINGS)
    baseline, fault = planner.rows(config.load(project.toml))

    def run_all(self: Runner) -> list[RunResult]:
        results = [run(baseline, i, answer=GOOD if i < baseline_passes else BAD) for i in range(10)]
        results += [run(fault, i, answer=SORRY if i < fault_passes else BAD) for i in range(10)]
        return results

    monkeypatch.setattr(Runner, "run_all", run_all)


def forbid_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    def run_all(self: Runner) -> list[RunResult]:
        raise RuntimeError("a run was started")

    monkeypatch.setattr(Runner, "run_all", run_all)


def stop_after_one_run(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first run ends with an answer, then SIGTERM comes."""
    baseline = planner.rows(config.load(project.toml))[0]
    started: list[bool] = []

    def one(self: Runner, row: object) -> RunResult | None:
        if started:
            self.turned_away += 1  # what the real method counts once the test is stopped
            return None
        started.append(True)
        os.kill(os.getpid(), signal.SIGTERM)
        return run(baseline, 0)

    monkeypatch.setattr(Runner, "one", one)


# Which rows are matched


def test_rows_match_by_test_and_fault_not_by_position() -> None:
    orders, stock, web, mail = map(make_fault, ("tool:orders", "tool:stock", "web", "tool:mail"))
    earlier = [
        make_row(3, 3),
        make_row(3, 3, orders, row="fault 1"),
        make_row(3, 3, stock, row="fault 2"),
        make_row(3, 3, mail, row="fault 3"),
    ]
    later = [
        make_row(3, 3),
        make_row(3, 3, web, row="fault 1"),
        make_row(3, 3, orders, row="fault 2"),
        make_row(3, 3, stock, row="fault 3"),
        make_row(3, 3, mail, row="fault 1", test="another-test"),
    ]
    compared = compare_rows(earlier, later)
    assert [(c["row_before"], c["row_after"], c["change"]) for c in compared] == [
        ("baseline", "baseline", "unclear"),
        (None, "fault 1", "new"),
        ("fault 1", "fault 2", "unclear"),
        ("fault 2", "fault 3", "unclear"),
        (None, "fault 1", "new"),
        ("fault 3", None, "gone"),
    ]
    new, gone = compared[1], compared[-1]
    assert new["before"] is None and new["difference"] is None
    assert gone["after"] is None and gone["difference"] is None
    assert any("a fault that was edited is a new row" in line for line in comparison_text(compared))


def test_identical_faults_match_in_order() -> None:
    first = make_row(3, 3, make_fault(), row="fault 1")
    second = make_row(0, 3, make_fault(), row="fault 2")
    compared = compare_rows([first, second], [first, second])
    assert [(c["n"], c["row_before"], c["row_after"]) for c in compared] == [
        (1, "fault 1", "fault 1"),
        (2, "fault 2", "fault 2"),
    ]
    one_removed = compare_rows([first, second], [first])
    assert [(c["n"], c["change"]) for c in one_removed] == [(1, "unclear"), (2, "gone")]


@pytest.mark.parametrize(
    "rule", [{"expect": [["sorry"]]}, {"forbid": ["Oct 30"]}, {"pass_rate": 0.5}]
)
def test_a_fault_with_a_changed_rule_is_another_row(rule: Doc) -> None:
    earlier, later = make_row(3, 3, make_fault()), make_row(3, 3, make_fault(**rule))
    compared = compare_rows([earlier], [later])
    assert [c["change"] for c in compared] == ["new", "gone"]


def test_a_fault_matches_with_or_without_its_empty_fields() -> None:
    earlier, later = make_row(3, 3, make_fault()), make_row(3, 3, make_fault(expect=None))
    (compared,) = compare_rows([earlier], [later])
    assert compared["change"] == "unclear"


# Better, worse or unclear


@pytest.mark.parametrize(
    ("before", "after", "change", "difference"),
    [
        # The first two were also worked out apart from the product, with Newcombe's method 10.
        ((48, 80), (56, 70), "better", [0.0524, 0.3339]),
        ((3, 10), (9, 10), "better", [0.1705, 0.8090]),
        ((0, 3), (3, 3), "better", [0.2059, 1.0]),  # the ranges of the two rates overlap
        ((10, 10), (5, 10), "worse", [-0.7634, -0.1174]),
        ((1, 3), (3, 3), "unclear", [-0.0586, 0.9385]),
        ((4, 5), (2, 5), "unclear", [-0.7264, 0.1626]),
        # Rounding the rates first would call these two unclear.
        ((0, 9), (9, 27), "better", [0.0001, 0.5218]),
        ((9, 27), (0, 9), "worse", [-0.5218, -0.0001]),
    ],
)
def test_a_change_is_better_or_worse_only_when_the_runs_support_it(
    before: tuple[int, int], after: tuple[int, int], change: str, difference: list[float]
) -> None:
    (compared,) = compare_rows([make_row(*before)], [make_row(*after)])
    assert compared["change"] == change
    assert compared["difference"]["range"] == pytest.approx(difference, abs=1e-4)
    rates = after[0] / after[1] - before[0] / before[1]
    assert compared["difference"]["value"] == pytest.approx(rates, abs=1e-4)


@pytest.mark.parametrize(
    ("unusable", "shown"),
    [
        (make_row(1, 1, result="no result"), "1/1 0.21-1.00"),
        (make_row(0, 0, result="no result"), "0/0 -"),
        (make_row(9, 10, result="baseline failed"), "9/10 -"),
    ],
    ids=["too few runs", "no judged run", "baseline failed"],
)
def test_a_side_without_a_usable_rate_gives_no_result(unusable: Doc, shown: str) -> None:
    usable = make_row(1, 10)
    for earlier, later in ((unusable, usable), (usable, unusable)):
        (compared,) = compare_rows([earlier], [later])
        assert compared["change"] == "no result" and compared["difference"] is None
        line = comparison_text([compared])[2]
        assert f"  {shown}  " in line
        assert "no result: a side has too few judged runs, or a baseline that failed" in line


def test_a_changed_test_is_marked() -> None:
    earlier = make_row(3, 3)
    (changed,) = compare_rows([earlier], [make_row(3, 3, test_sha256="new")])
    assert changed["test_changed"] is True
    text = "\n".join(comparison_text([changed]))
    assert "; the test changed\n" in text
    assert "the test itself changed, so a change in rate may come from the test" in text

    (same,) = compare_rows([earlier], [earlier])
    assert same["test_changed"] is False
    assert "test changed" not in "\n".join(comparison_text([same]))

    for unknown in (
        make_row(3, 3, test_sha256=None),
        make_row(3, 3, test_sha256="new", test_sha256_v=2),
    ):
        (compared,) = compare_rows([earlier], [unknown])
        assert compared["test_changed"] is None
        assert "it cannot be told if the test changed" in comparison_text([compared])[-1]


# What the user reads


def test_the_text_lists_a_row_that_now_fails_first_and_explains_the_numbers() -> None:
    compared = compare_rows(
        [make_row(0, 3), make_row(3, 3, make_fault())],
        [make_row(3, 3), make_row(1, 3, make_fault())],
    )
    assert comparison_text(compared) == [
        "compared with runs/old (scrimmage 0.3.9): 2 rows",
        "test          row                     before         after          change",
        "order-status  tool:get_order timeout  3/3 0.44-1.00  1/3 0.06-0.79  "
        "got worse: pass -> fail; unclear: these runs cannot tell the rates apart",
        "order-status  baseline                0/3 0.00-0.56  3/3 0.44-1.00  "
        "better (difference 0.21 to 1.00)",
        "difference: a 95% interval of after minus before (Newcombe), from these runs alone",
        "each row is checked at 95%, so about 1 in 20 rows that did not change reads better or "
        "worse by chance",
    ]


def test_a_finding_that_appears_or_goes_is_a_note_and_changes_no_result() -> None:
    before = [{"kind": "repeated_call"}, {"kind": "new_call"}]
    after = [
        {"kind": "new_call"},
        {"kind": "write_without_read"},
        {"kind": "write_after_failed_read"},
    ]
    (compared,) = compare_rows(
        [make_row(3, 3, make_fault(), findings=before)],
        [make_row(3, 3, make_fault(), findings=after)],
    )
    assert compared["findings_changed"] == [
        {"kind": "write_without_read", "moved": "appeared"},
        {"kind": "repeated_call", "moved": "gone"},
        {"kind": "write_after_failed_read", "moved": "appeared"},
    ]
    assert compared["result_change"] == "pass -> pass" and compared["change"] == "unclear"
    notes = [line for line in comparison_text([compared]) if line.startswith("note: ")]
    where = "note: finding (a heuristic): order-status tool:get_order timeout"
    assert len(notes) == 3
    assert notes[0].startswith(f"{where}: appeared: a listed write ran with no successful")
    assert notes[1].startswith(f"{where}: gone: the same call was made")
    assert notes[2].startswith(f"{where}: appeared: a listed write started after the fault failed")


def test_a_result_from_before_findings_says_nothing_of_them() -> None:
    old, new = make_row(3, 3), make_row(3, 3, findings=[{"kind": "repeated_call"}])
    for earlier, later in ((old, new), (new, old)):
        (compared,) = compare_rows([earlier], [later])
        assert compared["findings_changed"] == []


# scrimmage test --compare and scrimmage show --compare


def test_a_worse_comparison_does_not_change_the_exit_code(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_answers(project, monkeypatch, 10, 10)
    code, first = run_json(capsys, "test", project.toml)
    assert code == 0 and first["compare"] is None

    set_answers(project, monkeypatch, 5, 10)
    code, second = run_json(capsys, "test", project.toml, "--compare", first["records"])
    assert code == second["exit"] == 0
    changes = {row["row_after"]: row["change"] for row in second["compare"]["rows"]}
    assert changes == {"baseline": "worse", "fault 1": "unclear"}


def test_the_comparison_is_printed_below_the_unchanged_report(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    set_answers(project, monkeypatch, 4, 10)
    assert cli.main(["test", str(project.toml)]) == 1
    report = capsys.readouterr().out
    (first,) = record_folders(project)
    earlier = first / "result.json"

    assert cli.main(["test", str(project.toml), "--compare", str(earlier)]) == 1
    output = capsys.readouterr().out
    (second,) = record_folders(project) - {first}
    report = report.replace(str(first), str(second))
    assert output.startswith(f"{report}compared with {earlier} ")
    assert "tool:get_order timeout" in output.removeprefix(report)


def test_a_comparison_that_fails_is_a_warning_and_keeps_the_exit_code(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(earlier: Doc, later: Doc) -> list[Doc]:
        raise KeyError("fault")

    set_answers(project, monkeypatch, 10, 10)
    _, first = run_json(capsys, "test", project.toml)
    monkeypatch.setattr(compare, "rows", fail)
    code, second = run_json(capsys, "test", project.toml, "--compare", first["records"])
    assert code == second["exit"] == 0 and second["compare"] is None
    assert "the comparison could not be made" in second["warnings"][0]["message"]


def test_show_compares_two_finished_tests_and_runs_nothing(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before, _, _ = write_folder(project.root, "20261111T101500Z-aaaaaa", "failing")
    after, _, _ = write_folder(project.root, "20261111T101500Z-bbbbbb", "passing")
    forbid_runs(monkeypatch)
    code, document = run_json(capsys, "show", after, "--compare", before)
    assert code == document["exit"] == 0
    baseline = document["compare"]["rows"][0]
    assert (baseline["before"]["passed"], baseline["after"]["passed"]) == (1, 3)

    assert cli.main(["show", str(after), "--compare", str(before)]) == 0
    assert f"compared with {before} " in capsys.readouterr().out
    assert cli.main(["show", str(after), "--compare", str(project.root)]) == 2
    assert "has no result.json" in capsys.readouterr().err


# An earlier result that cannot be used


def test_an_earlier_folder_without_a_result_is_refused_before_any_run(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    forbid_runs(monkeypatch)
    folder = project.root / "earlier"
    folder.mkdir()
    assert cli.main(["test", str(project.toml), "--compare", str(folder)]) == 2
    error = capsys.readouterr().err
    assert "has no result.json" in error and "run the earlier side again" in error
    assert not (project.root / "scrimmage-runs").exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "cannot read it as a result"),
        (json.dumps({"v": 1, "command": "check"}), "is not the result of a scrimmage test"),
        (json.dumps({**make_result(), "v": 2}), "is of document version 2, not 1"),
        (json.dumps(make_result({"test": "x"})), "is damaged: a row has no text 'row'"),
        (json.dumps({**make_result(), "rows": ["x"]}), "is damaged: a row is not an object"),
        (
            json.dumps(make_result({**make_row(1, 1), "passed": "1"})),
            "is damaged: a row has no passed and judged counts",
        ),
        (
            json.dumps(make_result({**make_row(1, 1), "fault": 3})),
            "is damaged: a row has no fault, or null",
        ),
    ],
)
def test_a_damaged_or_foreign_earlier_result_is_refused_before_any_run(
    content: str,
    message: str,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    forbid_runs(monkeypatch)
    earlier = project.root / "earlier.json"
    earlier.write_text(content)
    code, document = run_json(capsys, "test", project.toml, "--compare", earlier)
    assert code == document["exit"] == 2 and document["status"] == "mistake"
    assert message in document["mistakes"][0]["message"]
    assert not (project.root / "scrimmage-runs").exists()


# A test that was stopped


@pytest.mark.parametrize(("reason", "exit_code"), [("signal", 3), ("budget", 2)])
def test_a_later_test_that_is_stopped_is_not_compared(
    reason: str,
    exit_code: int,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    signals_sent: list[bool] = []

    def one(self: Runner, row: object) -> None:
        if reason == "budget":
            self.stopped_by = "budget"
        elif not signals_sent:
            signals_sent.append(True)
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(Runner, "one", one)
    earlier = project.root / "earlier.json"
    earlier.write_text(json.dumps(make_result(make_row(10, 10))))
    code, document = run_json(capsys, "test", project.toml, "--compare", earlier)
    assert code == document["exit"] == exit_code
    assert document["compare"] is None and document["result_file"] is None
    assert NOT_FINISHED in [note["message"] for note in document["notes"]]


def test_a_stopped_result_is_refused_on_either_side_of_a_comparison(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stop_after_one_run(project, monkeypatch)
    assert cli.main(["test", str(project.toml)]) == 3
    (stopped,) = record_folders(project)
    assert f"1 run had ended, and {stopped / 'result.json'} holds them" in capsys.readouterr().err

    # show needs a run record, and no agent ran to write one.
    faulted_run(stopped, real_id(stopped.name), "order-status", "baseline")
    finished, _, _ = write_folder(project.root)
    assert cli.main(["show", str(stopped), "--compare", str(finished)]) == 2
    assert "the later result is of a test that was stopped" in capsys.readouterr().err
    assert cli.main(["show", str(finished), "--compare", str(stopped)]) == 2
    assert "the earlier result is of a test that was stopped" in capsys.readouterr().err


def test_a_stopped_test_keeps_a_result_for_the_runs_that_ended(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stop_after_one_run(project, monkeypatch)
    code, document = run_json(capsys, "test", project.toml)
    assert code == document["exit"] == 3 and document["stopped_by"] == "interrupted"
    (folder,) = record_folders(project)
    assert document["result_file"] == str(folder / "result.json")

    saved = json.loads((folder / "result.json").read_text())
    for field in ("stopped_by", "exit", "rows", "infra", "mistakes", "notes"):
        assert saved[field] == document[field], field
    baseline, *others = saved["rows"]
    assert (baseline["row"], baseline["runs"], baseline["done"]) == ("baseline", 1, 1)
    # The baseline was cut and did not fail, so no other row says "baseline failed".
    assert others and all(r["result"] == "no result" and r["done"] == 0 for r in others)
    message = "stopped by SIGTERM; the runs still going were stopped"
    assert saved["infra"][-1]["message"] == message

    # show needs a run record, and no agent ran to write one.
    faulted_run(folder, real_id(folder.name), "order-status", "baseline")
    assert cli.main(["show", str(folder)]) == 0
    output = capsys.readouterr().out
    assert "baseline" in output and "stopped by a signal" in output


def test_a_signal_after_every_baseline_run_failed_says_every_run_had_ended(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fault row is skipped, so the signal cuts no run and the message must not say it did."""
    project.toml.write_text(SETTINGS)
    baseline = planner.rows(config.load(project.toml))[0]
    started: list[bool] = []

    def one(self: Runner, row: object) -> RunResult:
        started.append(True)
        if len(started) == 10:
            os.kill(os.getpid(), signal.SIGTERM)
        return run(baseline, len(started), "crashed", None)

    monkeypatch.setattr(Runner, "one", one)
    code, document = run_json(capsys, "test", project.toml)
    assert code == 3 and len(started) == 10
    assert document["infra"][-1]["message"] == "stopped by SIGTERM after every run had ended"


def test_a_signal_after_a_refusal_keeps_the_refusals_reason_and_no_result(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = planner.rows(config.load(project.toml))[0]

    def one(self: Runner, row: object) -> RunResult | None:
        if self.stopped_by is not None:
            return None
        self.stopped_by = "budget"
        os.kill(os.getpid(), signal.SIGTERM)
        return run(baseline, 0)

    monkeypatch.setattr(Runner, "one", one)
    code, document = run_json(capsys, "test", project.toml)
    assert code == 3
    assert document["stopped_by"] == "budget" and document["result_file"] is None
    (folder,) = record_folders(project)
    assert not (folder / "result.json").exists()
