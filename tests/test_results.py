"""The result.json file that a finished test leaves in its records folder."""

import errno
import json
import os
import signal
import stat
from pathlib import Path
from typing import Any

import pytest

from conftest import Project
from report_cases import AGENT, FAULT, TEST, load, run
from scrimmage import cli, config, plan, results, runner
from scrimmage.records import Refused, read_regular
from scrimmage.redact import REMOVED
from scrimmage.run_findings import row_reports
from scrimmage.runner import Runner, RunResult, row_json

pytestmark = pytest.mark.usefixtures("signals_kept")

SETTINGS = AGENT + TEST + FAULT


def skip_run(self: Runner, row: plan.Row) -> None:
    """Replaces Runner.one, so a test finishes without starting the agent."""


def stop_by_signal(self: Runner, row: plan.Row) -> None:
    os.kill(os.getpid(), signal.SIGTERM)


def stop_by_budget(self: Runner, row: plan.Row) -> None:
    self.stopped_by = "budget"


def break_runner(self: Runner, row: plan.Row) -> None:
    raise RuntimeError("the runner broke")


def disk_full(*args: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def press_ctrl_c(*args: object) -> None:
    raise KeyboardInterrupt


def run_json(project: Project) -> tuple[int, dict[str, Any]]:
    """Run scrimmage test --json and return its exit code and its document."""
    code = cli.main(["test", "--json", str(project.toml)])
    return code, json.loads(project.capsys.readouterr().out)


def row_hashes(settings: str) -> dict[str, object]:
    """The hash of what each row was tested by."""
    cfg = load(settings)
    rows = [row_json(report, cfg.agent) for report in row_reports(cfg, [])]
    return {str(row["row"]): row["test_sha256"] for row in rows}


# Writing the file


def test_only_the_owner_can_read_the_file_and_it_holds_the_printed_document(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Runner, "one", skip_run)
    old_umask = os.umask(0)
    try:
        _, printed = run_json(project)
    finally:
        os.umask(old_umask)
    file = Path(printed["records"]) / "result.json"
    assert printed.pop("result_file") == str(file)
    assert file.read_text() == json.dumps(printed, indent=2) + "\n"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert list(file.parent.iterdir()) == [file]


@pytest.mark.parametrize("stopped", [False, True])
def test_a_value_from_the_environment_is_not_in_the_file(
    stopped: bool, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "qv-0123456789abcdef"
    monkeypatch.setenv("ORDER_KEY", secret)
    project.edit('"order-status"', '"order-${ORDER_KEY}"')

    def one(self: Runner, row: plan.Row) -> RunResult:
        if stopped:
            os.kill(os.getpid(), signal.SIGTERM)
        return run(row, 0, answer=f"The key is {secret}")

    monkeypatch.setattr(Runner, "one", one)
    _, printed = run_json(project)
    saved = Path(printed["result_file"]).read_text()
    assert (json.loads(saved)["stopped_by"] == "interrupted") is stopped
    assert secret not in saved
    assert f"order-{REMOVED}" in saved and f"The key is {REMOVED}" in saved


@pytest.mark.parametrize(
    ("one", "exit_code"), [(stop_by_signal, 3), (break_runner, 3), (stop_by_budget, 2)]
)
def test_a_test_that_did_not_finish_writes_no_file(
    one: Any, exit_code: int, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Runner, "one", one)
    code, printed = run_json(project)
    assert code == exit_code
    assert printed["result_file"] is None
    assert list((project.root / "scrimmage-runs").rglob("result.json")) == []


def test_a_signal_while_the_report_is_built_writes_no_file(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_report = runner.build_report

    def build_then_stop(*args: Any) -> runner.Report:
        report = build_report(*args)
        os.kill(os.getpid(), signal.SIGTERM)
        return report

    monkeypatch.setattr(Runner, "one", skip_run)
    monkeypatch.setattr(runner, "build_report", build_then_stop)
    code, printed = run_json(project)
    assert code == 3
    assert printed["infra"] == [{"message": "stopped by SIGTERM"}]
    [folder] = [path for path in (project.root / "scrimmage-runs").iterdir() if path.is_dir()]
    assert list(folder.iterdir()) == []


def test_a_full_disk_is_a_warning_and_leaves_no_half_written_file(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Runner, "one", skip_run)
    expected_code, _ = run_json(project)

    monkeypatch.setattr(os, "replace", disk_full)
    code, printed = run_json(project)
    warning = "result.json was not written: No space left on device"
    assert code == printed["exit"] == expected_code
    assert printed["warnings"] == [{"message": warning}]
    assert printed["result_file"] is None
    assert list(Path(printed["records"]).iterdir()) == []

    assert cli.main(["test", str(project.toml)]) == expected_code
    assert warning in project.capsys.readouterr().err


def test_ctrl_c_while_writing_leaves_no_half_written_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "replace", press_ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        results.write(tmp_path, {"v": 1})
    assert list(tmp_path.iterdir()) == []


def test_two_tests_started_in_the_same_second_get_their_own_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suffixes = iter(["aaaaaa", "aaaaaa", "bbbbbb"])
    monkeypatch.setattr(runner, "folder_suffix", lambda: next(suffixes))
    first = runner.new_store(tmp_path, "20261111T120000Z")
    second = runner.new_store(tmp_path, "20261111T120000Z")
    assert first.folder.name == "20261111T120000Z-aaaaaa"
    assert second.folder.name == "20261111T120000Z-bbbbbb"

    monkeypatch.setattr(runner, "folder_suffix", lambda: "aaaaaa")
    with pytest.raises(RuntimeError, match="5 tries"):
        runner.new_store(tmp_path, "20261111T120000Z")


# Reading the file


def test_a_result_is_read_by_its_folder_or_its_file(tmp_path: Path) -> None:
    document: dict[str, object] = {"v": 1, "command": "test"}
    file = results.write(tmp_path, document)
    assert results.read(tmp_path) == (document, [])
    assert results.read(file) == (document, [])


@pytest.mark.parametrize(
    ("content", "problem"),
    [('{"v": 1, "command": "te', "cannot read it as a result"), ('{"v": 2}', "version 2, not 1")],
)
def test_a_half_written_or_newer_file_is_not_a_result(
    content: str, problem: str, tmp_path: Path
) -> None:
    (tmp_path / "result.json").write_text(content)
    document, [message] = results.read(tmp_path)
    assert document is None and problem in message


def test_a_link_to_a_result_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "records"
    folder.mkdir()
    file = results.write(folder, {"v": 1})
    link = tmp_path / "link"
    for target in (file, folder):
        link.symlink_to(target)
        document, [message] = results.read(link)
        assert document is None and "is a symbolic link" in message
        link.unlink()


def test_a_file_swapped_for_a_link_after_the_check_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = results.write(tmp_path, {"v": 1})
    link = tmp_path / "link"
    link.symlink_to(file)
    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", os.stat)  # the check sees the file and not the link
        with pytest.raises((Refused, OSError)):
            read_regular(link, results.MAX_BYTES)


def test_a_file_of_another_user_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    results.write(tmp_path, {"v": 1})
    another_user = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: another_user)
    document, [message] = results.read(tmp_path)
    assert document is None and "is owned by another user" in message


def test_a_file_over_the_size_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = results.write(tmp_path, {"v": 1})
    monkeypatch.setattr(results, "MAX_BYTES", file.stat().st_size)
    assert results.read(tmp_path) == ({"v": 1}, [])
    monkeypatch.setattr(results, "MAX_BYTES", file.stat().st_size - 1)
    document, [message] = results.read(tmp_path)
    assert document is None and "is over" in message


def test_a_pipe_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "result.json")
    document, [message] = results.read(tmp_path)
    assert document is None and "is not a plain file" in message


# What a row holds


def test_a_fault_row_holds_only_the_rules_the_fault_sets_itself() -> None:
    fault_without_rules = (
        '[[test.fault]]\ncall = "tool:get_stock"\ndo = "timeout"\nwhen = "first 1"\n'
    )
    cfg = load(SETTINGS + 'forbid = ["Oct 30"]\npass_rate = 0.5\n' + fault_without_rules)
    faults: list[Any] = [row_json(row, cfg.agent)["fault"] for row in row_reports(cfg, [])]
    assert faults[0] is None  # the baseline
    rules = [(fault["expect"], fault["forbid"], fault["pass_rate"]) for fault in faults[1:]]
    assert rules == [([["unable", "sorry"]], ["Oct 30"], 0.5), (None, None, None)]


BOTH_ROWS = {"baseline", "fault 1"}


@pytest.mark.parametrize(
    ("old", "new", "changed_rows"),
    [
        ("order 1234", "order 9999", BOTH_ROWS),
        ('["shipped", ', '["delivered", ', {"baseline"}),  # the fault has its own expect
        ('["refunded"]', '["refunded", "lost"]', BOTH_ROWS),
        ('["unable", "sorry"]', '["unable"]', {"fault 1"}),
        ('returns = "12"', 'returns = "13"', BOTH_ROWS),
        ("runs     = 3", "run_timeout = 31", BOTH_ROWS),
        ("runs     = 3", 'real = ["tool:get_order"]', BOTH_ROWS),
        ("runs     = 3", 'writes = ["tool:get_order"]', BOTH_ROWS),
        ("runs     = 3", 'evaluator = "a.b:score"', BOTH_ROWS),
        ('"acme.tools:get_order", "acme.tools:get_stock"',
         '"acme.tools:get_stock", "acme.tools:get_order"', BOTH_ROWS),
        ('do     = "timeout"', 'do = "timeout"\nallow_writes = true', {"fault 1"}),
        # A comparison measures the agent's code, so new code is not a changed test.
        ("acme.agent:answer", "acme.better:answer", set()),
        ("runs     = 3", "runs = 8", set()),
    ],
)  # fmt: skip
def test_a_rows_hash_changes_only_when_what_it_was_tested_by_changes(
    old: str, new: str, changed_rows: set[str]
) -> None:
    assert old in SETTINGS
    before, after = row_hashes(SETTINGS), row_hashes(SETTINGS.replace(old, new))
    assert {name for name in before if before[name] != after[name]} == changed_rows


def test_the_hash_is_the_same_as_in_earlier_releases() -> None:
    """Otherwise every comparison with an older result would say that the test changed."""
    expected = {
        "baseline": "2ed86a08ca46f29045c7500de50c9e39256ac5d0691e71b41e88cb9f046f072b",
        "fault 1": "89dfad21941dcfd720832fdf63ad9c367db8192c5b2e609c203c6478dc4d7694",
    }
    assert results.HASH_VERSION == 1
    assert row_hashes(SETTINGS) == expected
    assert row_hashes(SETTINGS.replace("runs     = 3", "writes = []")) == expected


# A test that a signal stopped


@pytest.mark.parametrize(
    ("outcome", "fault_result"), [("crashed", "baseline failed"), ("stopped", "no result")]
)
def test_a_baseline_that_a_signal_cut_did_not_fail(outcome: str, fault_result: str) -> None:
    cfg = load(SETTINGS)
    baseline = plan.rows(cfg)[0]
    runs = [run(baseline, i, outcome, None) for i in range(3)]
    _, fault = row_reports(cfg, runs, interrupted=True)
    assert fault.shown == fault_result


def test_the_runner_counts_the_runs_a_signal_cut(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = config.load(project.toml)
    baseline = plan.rows(cfg)[0]
    test_runner = Runner(cfg)

    def stop_as_the_run_opens(*args: object, **options: object) -> None:
        test_runner.cancelled = True

    monkeypatch.setattr(test_runner.server, "open_run", stop_as_the_run_opens)
    monkeypatch.setattr(test_runner.server, "close_run", lambda run: None)
    try:
        test_runner.stopped_rows.add((baseline.test.name, baseline.name))
        assert test_runner.one_now(baseline) is None
        assert test_runner.cut([]) == 0  # a refusal stopped the row and not a signal

        test_runner.stopped_rows.clear()
        assert test_runner.one_now(baseline) is None
        assert test_runner.cut([]) == 1
        assert test_runner.one_now(baseline) is None  # already cancelled
        assert test_runner.cut([]) == 2
        assert test_runner.cut([run(baseline, 0, "stopped", None), run(baseline, 1)]) == 3
    finally:
        test_runner.server.server.server_close()
