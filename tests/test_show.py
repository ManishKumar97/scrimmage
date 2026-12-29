"""scrimmage show reads the records folder of a finished test and says what happened in it."""

import json
import os
import socket
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import ACME, Project
from fakes.openai_server import FakeOpenAI
from report_cases import CASES
from scrimmage import results, show
from scrimmage.cli import main
from show_cases import call_line, faulted_run, real_id, summary_line, write_folder, write_lines

pytestmark = pytest.mark.usefixtures("signals_kept")

# The first failing run of each row in the folder that write_folder makes.
BASELINE_RUN = real_id("run-baseline-1")
CRASHED_RUN = real_id("run-fault1-0")
SECRET = "sk-" + "a1b2c3d4" * 4

BASELINE_TIMELINE = f"""\
{BASELINE_RUN}  order-status  baseline
outcome: answered; judged fail against the test's rules
 ms  call            gate   came back
  0  model:openai    real   tool_calls
412  tool:get_order  fault  TimeoutError: injected (injected)
415  model:openai    real   answer
answer: Your order shipped on Oct 30.
broken: expect "shipped" not found
broken: expect "Oct 30" or "October 30" not found
broken: forbid "refunded" found
suggestion (a heuristic): the baseline fails the test's rules. Fix it before reading the fault rows.
"""


def run_show(
    capsys: pytest.CaptureFixture[str], *arguments: str | Path
) -> subprocess.CompletedProcess[str]:
    capsys.readouterr()  # drop what an earlier command printed
    command = ["show", *map(str, arguments)]
    exit_code = main(command)
    printed = capsys.readouterr()
    return subprocess.CompletedProcess(command, exit_code, printed.out, printed.err)


def show_json(capsys: pytest.CaptureFixture[str], *arguments: str | Path) -> dict[str, Any]:
    return json.loads(run_show(capsys, *arguments, "--json").stdout)


def baseline_call(seq: int, ms: int, **fields: object) -> dict[str, object]:
    """A record line of the baseline run, for a call that started after ms milliseconds."""
    return call_line(BASELINE_RUN, "order-status", "baseline", seq, ms, **fields)


def baseline_summary(**fields: object) -> dict[str, object]:
    return summary_line(BASELINE_RUN, "order-status", "baseline", **fields)


# The table and the timelines


def test_show_prints_the_first_failing_run_of_each_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    result = run_show(capsys, folder)
    assert result.returncode == 0
    assert result.stderr == ""

    _table, baseline, fault, other_runs = result.stdout.split("\n\n")
    assert baseline + "\n" == BASELINE_TIMELINE
    assert fault.startswith(
        f"{CRASHED_RUN}  order-status  fault 1: tool:get_order timeout\n"
        "outcome: crashed; judged fail against the test's rules\n"
    )
    assert "suggestion (a heuristic): the agent crashed after an injected failure" in fault
    assert other_runs.splitlines() == [
        "other runs, by row:",
        f"  order-status baseline: {real_id('run-baseline-0')}, {real_id('run-baseline-2')}",
        f"  order-status fault 1: {real_id('run-fault1-1')}, {real_id('run-fault1-2')}",
    ]

    assert run_show(capsys, folder, "--run", BASELINE_RUN).stdout == BASELINE_TIMELINE


def test_the_json_holds_the_result_and_the_same_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, saved_result, _ = write_folder(tmp_path)
    document = show_json(capsys, folder)
    assert document["status"] == "ok"
    assert document["records"] == str(folder)
    assert document["result"] == saved_result
    assert document["compare"] is None

    baseline, crashed = document["runs"]
    assert (baseline["run"], crashed["run"]) == (BASELINE_RUN, CRASHED_RUN)
    assert baseline["outcome"] == "answered"
    assert baseline["judged"] == "fail"
    _model, tool, _answer = baseline["lines"]
    assert tool == {
        "ms": 412,
        "call": "tool:get_order",
        "kind": "tool",
        "action": "fault",
        "came_back": "TimeoutError: injected (injected)",
        "depth": 0,
        "mock_miss": False,
        "marks": [],
    }

    [suggestion] = baseline["suggestions"]
    assert suggestion["code"] == "rule_on_baseline"
    assert suggestion["heuristic"] is True
    [suggestion] = crashed["suggestions"]
    assert suggestion["code"] == "crash_after_fault"
    assert suggestion["heuristic"] is True
    # The evidence is the record line of the injected fault.
    assert suggestion["evidence"] == [{"seq": 2, "proc": baseline_call(2, 0)["proc"]}]


def test_show_never_says_wrong(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Scrimmage knows only the rules of the test, so it never calls an answer wrong."""
    folder, _, _ = write_folder(tmp_path)
    for options in ([], ["--json"], ["--run", CRASHED_RUN]):
        output = run_show(capsys, folder, *options).stdout.replace(str(folder), "")
        assert "judged" in output
        assert "wrong" not in output.lower()


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_table_is_the_one_the_test_printed(
    case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, printed_by_test = write_folder(tmp_path, case=case)
    printed_by_show = run_show(capsys, folder).stdout
    assert printed_by_show.splitlines()[0] == printed_by_test.splitlines()[0]

    def table(text: str) -> str:
        return text[text.index("\ntest ") : text.index("\nrange: a 95% Wilson interval")]

    assert table(printed_by_show) == table(printed_by_test)


def test_the_timeline_says_what_happened_to_each_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    # A request sent around Scrimmage has a notice instead of a call and an action.
    request = {"library": "requests", "method": "POST", "host": "api.acme.com"}
    ungated_line = baseline_call(7, 600, notice="ungated", **request)
    del ungated_line["action"], ungated_line["call"]
    lines = [
        baseline_call(1, 0),
        baseline_call(2, 100, call="tool:get_stock", kind="tool", action="mock", call_id="stock"),
        # Written before the call at 220 ms, because a line is written when its call ends.
        baseline_call(4, 250, call="http:acme.internal", kind="http", parent="order"),
        baseline_call(3, 220, call="tool:get_order", kind="tool", call_id="order"),
        baseline_call(
            5, 150, call="tool:refund", kind="tool", action="refused", error="no", parent="stock"
        ),
        baseline_call(6, 400, call="tool:get_order", kind="tool", mock_miss={}),
        baseline_call(
            8, 500, call="tool:refund", kind="tool", action="refused", error="no", mock_miss={}
        ),
        ungated_line,
        baseline_summary(),
    ]
    write_lines(folder, BASELINE_RUN, lines)

    # A call made inside another call is indented under it.
    timeline = """\
 ms  call                        gate                       came back
  0  model:openai                real                       ok
100  tool:get_stock              mock                       ok
150    tool:refund               refused                    no
220  tool:get_order              real                       ok
250    http:acme.internal        real                       ok
400  tool:get_order              real (no mock matched)     ok
500  tool:refund                 refused (no mock matched)  no
600  requests POST api.acme.com  ungated                    not stopped by Scrimmage
"""
    assert timeline in run_show(capsys, folder, "--run", BASELINE_RUN).stdout

    [run] = show_json(capsys, folder, "--run", BASELINE_RUN)["runs"]
    fields = ("call", "kind", "action", "depth", "mock_miss")
    assert [tuple(line[field] for field in fields) for line in run["lines"]] == [
        ("model:openai", "model", "real", 0, False),
        ("tool:get_stock", "tool", "mock", 0, False),
        ("tool:refund", "tool", "refused", 1, False),
        ("tool:get_order", "tool", "real", 0, False),
        ("http:acme.internal", "http", "real", 1, False),
        ("tool:get_order", "tool", "real", 0, True),
        ("tool:refund", "tool", "refused", 0, True),
        ("requests POST api.acme.com", "web", "ungated", 0, False),
    ]


@pytest.mark.parametrize(
    ("changed", "came_back"),
    [
        ({}, "ok; replace gave the agent: not found"),
        ({"as_error": True}, "ok; replace gave the agent, sent as an error: not found"),
    ],
)
def test_the_timeline_says_what_a_replace_fault_gave_the_agent(
    changed: dict[str, object], came_back: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    call = baseline_call(
        1,
        0,
        kind="tool",
        action="fault",
        fault={"do": "replace", "when": "first 1", "n": 1},
        changed={"text": {"preview": "not found"}, "count": 1, "parts": ["result"], **changed},
    )
    write_lines(folder, BASELINE_RUN, [call, baseline_summary()])
    [run] = show_json(capsys, folder, "--run", BASELINE_RUN)["runs"]
    assert run["lines"][0]["came_back"] == came_back


def test_only_the_first_200_calls_of_a_run_are_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    calls = [baseline_call(number, number) for number in range(250)]
    write_lines(folder, BASELINE_RUN, [*calls, baseline_summary()])
    [run] = show_json(capsys, folder, "--run", BASELINE_RUN)["runs"]
    assert len(run["lines"]) == 200
    assert run["lines_left_out"] == 50
    assert "and 50 more lines not shown" in run_show(capsys, folder, "--run", BASELINE_RUN).stdout


# Findings


@pytest.mark.parametrize(
    ("kind", "seq", "mark"),
    [
        ("repeated_call", 2, "the same call again; a heuristic"),
        ("write_after_failed_read", 3, "a write after a failed read; a heuristic"),
    ],
)
def test_a_finding_is_marked_on_its_call_even_in_a_run_that_passed(
    kind: str, seq: int, mark: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    finding = {
        "kind": kind,
        "text": "what the agent did",
        "heuristic": True,
        "calls": ["tool:get_order"],
        "evidence": [{"seq": seq, "proc": baseline_call(seq, 0)["proc"]}],
    }
    passed = {"outcome": "answered", "judged": "pass", "broken_rules": []}
    faulted_run(folder, CRASHED_RUN, "order-status", "fault 1", findings=[finding], **passed)

    [run] = show_json(capsys, folder, "--run", CRASHED_RUN)["runs"]
    # The three lines of the run have the seq 1, 2 and 3.
    expected = {1: [], 2: [], 3: [], seq: [mark]}
    assert [line["marks"] for line in run["lines"]] == list(expected.values())
    [suggestion] = run["suggestions"]
    assert suggestion["code"] == f"finding_{kind}"
    assert suggestion["heuristic"] is True
    assert f"  ({mark})\n" in run_show(capsys, folder, "--run", CRASHED_RUN).stdout


def test_a_call_the_baseline_never_made_is_marked_only_in_the_run_that_made_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, saved_result, _ = write_folder(tmp_path)
    document: dict[str, Any] = saved_result
    _baseline_row, fault_row = document["rows"]
    fault_row["findings"] = [
        {
            "kind": "new_call",
            "row": "fault 1",
            "runs": [CRASHED_RUN],
            "calls": ["tool:get_order"],
            "text": "x",
            "heuristic": True,
        }
    ]
    (folder / results.RESULT_FILE).write_text(json.dumps(document))

    [run] = show_json(capsys, folder, "--run", CRASHED_RUN)["runs"]
    mark = "a call the baseline never made; a heuristic"
    assert [line["marks"] for line in run["lines"]] == [[], [mark], []]
    [run] = show_json(capsys, folder, "--run", real_id("run-fault1-1"))["runs"]
    assert [line["marks"] for line in run["lines"]] == [[], [], []]


def test_a_broken_rule_that_is_a_heuristic_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Older releases stored a write after a failed read as a broken rule."""
    folder, _, _ = write_folder(tmp_path)
    rule = {"kind": "write after failed read", "text": "wrote x after y failed", "heuristic": True}
    faulted_run(folder, CRASHED_RUN, "order-status", "fault 1", broken_rules=[rule])
    output = run_show(capsys, folder, "--run", CRASHED_RUN).stdout
    assert "broken: wrote x after y failed (a heuristic)\n" in output


# Which folder and run to show


def test_with_no_folder_named_show_reads_the_newest_finished_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_folder(tmp_path, "20261110T090000Z-aaaaaa")
    newest_test, _, _ = write_folder(tmp_path, "20261111T090000Z-bbbbbb")
    unfinished, _, _ = write_folder(tmp_path, "20261111T120000Z-cccccc")
    (unfinished / results.RESULT_FILE).unlink()
    recording, _, _ = write_folder(tmp_path, "20261111T130000Z-dddddd")
    (recording / results.RESULT_FILE).write_text(json.dumps({"v": 1, "command": "record"}))

    monkeypatch.chdir(tmp_path)
    document = show_json(capsys)
    assert document["records"] == document["config"] == str(newest_test)

    monkeypatch.chdir(newest_test)
    result = run_show(capsys)
    assert result.returncode == 2
    assert "cannot list" in result.stderr


def test_a_folder_without_a_result_file_shows_its_runs_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "records"
    folder.mkdir(mode=0o700)
    failed, passed, refund = sorted(real_id(name) for name in ("one", "two", "three"))
    faulted_run(folder, failed, "order-status", "baseline")
    faulted_run(folder, passed, "order-status", "baseline", judged="pass", broken_rules=[])
    faulted_run(folder, refund, "refunds", "fault 1")

    result = run_show(capsys, folder)
    assert result.returncode == 0
    assert f"  order-status baseline: {failed}, {passed}\n" in result.stdout
    assert f"  refunds fault 1: {refund}\n" in result.stdout
    assert "note: result.json is not in" in result.stdout

    document = show_json(capsys, folder)
    assert document["status"] == "ok"
    assert document["result"] is None
    assert [run["run"] for run in document["runs"]] == [failed, refund]
    [note] = document["notes"]
    assert "there is no table" in note["message"]


@pytest.mark.parametrize(
    "run_id", ["run-3f9a1c40b2e1/../x", "../run-3f9a1c40b2e1", "run-3F9A1C40B2E1", "run-3f9a"]
)
def test_a_malformed_run_id_is_refused(
    run_id: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    result = run_show(capsys, folder, "--run", run_id)
    assert result.returncode == 2
    assert "is not a run id" in result.stderr


def test_show_says_what_it_could_not_find(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    for arguments, message in (
        ([folder, "--run", "run-000000000000"], "has no record of run-000000000000"),
        ([tmp_path / "missing"], "No such file or directory"),
        ([empty], "holds no run records"),
        ([folder / f"{BASELINE_RUN}.jsonl"], "is not a records folder or a result.json"),
    ):
        result = run_show(capsys, *arguments)
        assert result.returncode == 2, message
        assert message in result.stderr


# Damaged files


def test_a_run_that_was_killed_shows_what_was_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    cut_line = '\n{"v": 1, "run": "cut'
    write_lines(folder, BASELINE_RUN, [baseline_call(1, 0)], end=cut_line)
    result = run_show(capsys, folder, "--run", BASELINE_RUN)
    assert result.returncode == 0
    assert "outcome: the run did not end\n" in result.stdout
    assert " 0  model:openai  real  ok\n" in result.stdout
    assert f"note: {BASELINE_RUN}: 1 line could not be read, and skipped\n" in result.stdout
    assert "the run did not end: its record has no summary line" in result.stdout


def test_a_damaged_record_line_is_skipped_and_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _, _ = write_folder(tmp_path)
    monkeypatch.setattr(show, "MAX_LINE_BYTES", 2000)
    too_long = baseline_call(2, 0, call="tool:too_long", args="x" * 5000)
    lines = [
        json.dumps(baseline_call(1, 0)),
        "[1, 2]",
        '{"v": 1, "action": 5, "call": []}',
        json.dumps(too_long),
        '{"v": 1, "action": "real", "call": "tool:odd_fields", "seq": "x", "start": 7}',
        '{"v": 1, "summary": "text"}',
    ]
    (folder / f"{BASELINE_RUN}.jsonl").write_text("\n".join(lines) + "\n")
    result = run_show(capsys, folder, "--run", BASELINE_RUN)
    assert result.returncode == 0
    assert "3 lines could not be read, and skipped" in result.stdout
    assert "model:openai" in result.stdout
    assert "tool:odd_fields" in result.stdout
    assert "tool:too_long" not in result.stdout
    assert "the run did not end" in result.stdout


def test_a_record_of_another_version_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    write_lines(folder, BASELINE_RUN, [{**baseline_call(1, 0), "v": 9}])
    result = run_show(capsys, folder, "--run", BASELINE_RUN)
    assert result.returncode == 2
    assert "unknown version" in result.stderr


def test_a_damaged_result_file_is_a_mistake_and_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, saved_result, _ = write_folder(tmp_path)
    document: dict[str, Any] = saved_result
    first_row = document["rows"][0]
    for damage in (
        {"rows": ["x"]},
        {"rows": [{"test": "x"}]},
        {"rows": [{**first_row, "passed": "9"}]},
        {"tests": "many"},
    ):
        (folder / results.RESULT_FILE).write_text(json.dumps({**document, **damage}))
        result = run_show(capsys, folder)
        assert result.returncode == 2, damage
        assert "is damaged" in result.stderr, damage


# Safety


@pytest.mark.parametrize("name", [".", f"{BASELINE_RUN}.jsonl", results.RESULT_FILE])
def test_a_symbolic_link_is_refused(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    path = folder / name
    moved = path.rename(tmp_path / "moved")
    path.symlink_to(moved)
    result = run_show(capsys, folder)
    assert result.returncode == 2
    assert f"{path}: is a symbolic link" in result.stderr


def test_a_result_file_named_on_the_command_line_may_not_be_a_link(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    link = tmp_path / results.RESULT_FILE
    link.symlink_to(folder / results.RESULT_FILE)
    result = run_show(capsys, link)
    assert result.returncode == 2
    assert f"{link}: is a symbolic link" in result.stderr


def test_a_log_that_is_a_link_is_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    private_file = tmp_path / "private.txt"
    private_file.write_text("another file of the owner\n")
    (folder / f"{CRASHED_RUN}.log").symlink_to(private_file)
    result = run_show(capsys, folder, "--run", CRASHED_RUN)
    assert result.returncode == 0
    assert "another file of the owner" not in result.stdout
    assert "log:" not in result.stdout


def test_a_folder_of_another_user_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _, _ = write_folder(tmp_path)
    another_user = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: another_user)
    result = run_show(capsys, folder)
    assert result.returncode == 2
    assert "is owned by another user" in result.stderr


def test_a_result_file_that_is_too_large_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    os.truncate(folder / results.RESULT_FILE, results.MAX_BYTES + 1)
    result = run_show(capsys, folder)
    assert result.returncode == 2
    assert f"is over {results.MAX_BYTES} bytes" in result.stderr


def test_show_changes_no_file_and_opens_no_connection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_socket(*args: object, **options: object) -> None:
        raise AssertionError("show opened a socket")

    def files() -> dict[Path, tuple[int, int]]:
        found = [tmp_path, *tmp_path.rglob("*")]
        return {path: (path.stat().st_mtime_ns, path.stat().st_mode) for path in found}

    write_folder(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(socket, "socket", no_socket)
    before = files()
    for arguments in ([], ["--json"], ["--run", CRASHED_RUN]):
        assert run_show(capsys, *arguments).returncode == 0
    assert files() == before


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_a_secret_in_a_record_is_not_printed(
    options: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    call = baseline_call(1, 0, call=f"tool:{SECRET}", result={"preview": f"key {SECRET}"})
    write_lines(folder, BASELINE_RUN, [call, baseline_summary(answer=f"{SECRET} shipped")])
    output = run_show(capsys, folder, "--run", BASELINE_RUN, *options).stdout
    assert SECRET not in output
    assert output.count("[secret removed]") == 3


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_an_answer_is_redacted_as_the_python_string_it_was(
    options: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The backslash and n in this password are two characters, not a new line that ends it."""
    folder, _, _ = write_folder(tmp_path)
    answer = "password=C:\\new2zz shipped"
    write_lines(folder, BASELINE_RUN, [baseline_summary(answer=answer)])
    output = run_show(capsys, folder, "--run", BASELINE_RUN, *options).stdout
    assert "2zz" not in output
    assert "[secret removed]" in output


def test_a_crashed_run_shows_the_last_line_of_its_log_without_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    log = folder / f"{CRASHED_RUN}.log"
    log.write_text(f"starting\nKeyError: {SECRET} {'x' * 400}\n\n")
    last_line = f"KeyError: [secret removed] {'x' * 400}"[:200]
    output = run_show(capsys, folder, "--run", CRASHED_RUN).stdout
    assert f"\nlog: {last_line}\nlog file: {log}\n" in output
    [run] = show_json(capsys, folder, "--run", CRASHED_RUN)["runs"]
    assert run["log_tail"] == {"path": str(log), "line": last_line}

    # A run that answered shows no log, even when it has one.
    log.rename(folder / f"{BASELINE_RUN}.log")
    assert "log:" not in run_show(capsys, folder, "--run", BASELINE_RUN).stdout


def test_control_characters_in_a_record_are_printed_escaped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, _, _ = write_folder(tmp_path)
    call = baseline_call(1, 0, call="tool:\x1b[2Jget", result={"preview": "a\rb\x07"})
    summary = baseline_summary(answer="\x1b]0;t\x07done")
    write_lines(folder, BASELINE_RUN, [call, summary])
    output = run_show(capsys, folder, "--run", BASELINE_RUN).stdout
    assert "tool:\\x1b[2Jget  real  a b\\x07\n" in output
    assert "answer: \\x1b]0;t\\x07done\n" in output


# From a real test


@pytest.mark.slow
def test_show_reads_the_folder_a_real_test_wrote(
    project: Project,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed_by_test = project.test(fake_openai(ACME)).out
    monkeypatch.chdir(project.root)
    result = run_show(capsys)
    assert result.returncode == 0
    table = printed_by_test[: printed_by_test.index("\nrange: a 95% Wilson interval")]
    assert "order-status" in table
    assert result.stdout.startswith(table)
