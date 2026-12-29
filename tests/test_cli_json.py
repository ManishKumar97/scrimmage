"""With --json a command prints one JSON document, whatever happens, even when a signal arrives.

The document's shape is described in schemas/cli.v1.json. Its exit field always equals the
exit code of the process.
"""

import importlib.metadata
import json
import os
import re
import signal
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from conftest import ACME, EXAMPLE_FAULT, Project
from fakes.openai_server import FakeOpenAI
from report_cases import CASES, FOLDER, GOLDEN, Case
from scrimmage import (
    capture,
    cli,
    compare,
    config,
    entry,
    findings,
    init,
    judge,
    outcomes,
    prices,
    record,
    render,
    results,
    runner,
    show,
    suggest,
    versions,
)
from scrimmage.runner import Runner
from show_cases import faulted_run, real_id, write_folder

pytestmark = pytest.mark.usefixtures("signals_kept")

SCRIMMAGE = str(Path(sys.executable).parent / "scrimmage")
VERSION = importlib.metadata.version("scrimmage")
CLI_SCHEMA = json.loads((cli.SCHEMAS / "cli.v1.json").read_text())


def closed(schema: Any) -> Any:
    """Copy a schema so that it refuses unknown fields and unknown values.

    The shipped schema accepts both, so an old reader can still read a newer document. Our own
    documents must hold only what the schema lists.
    """
    if isinstance(schema, list):
        return [closed(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    # An "if" only picks which rules apply, so it stays as it is.
    copy = {key: value if key == "if" else closed(value) for key, value in schema.items()}
    if "anyOf" in copy:
        copy["anyOf"] = [
            choice for choice in copy["anyOf"] if not choice.get("$comment", "").startswith("open:")
        ]
    if "properties" in copy:
        copy["additionalProperties"] = False
    return copy


def closed_cli_schema() -> dict[str, Any]:
    schema = closed(CLI_SCHEMA)
    # The envelope lists only the shared fields, so once closed it would refuse all others.
    _envelope, *command_rules = schema["allOf"]
    known_command = {"required": ["command"], "properties": {"command": {"enum": list(cli.EXITS)}}}
    schema["allOf"] = [*command_rules, known_command]
    return schema


SHIPPED = jsonschema.Draft202012Validator(CLI_SCHEMA)
CLOSED = jsonschema.Draft202012Validator(closed_cli_schema())


def validate(document: object) -> None:
    """Raise an error if the document does not fit the shipped schema and the closed one."""
    SHIPPED.validate(document)
    CLOSED.validate(document)


def run_process(
    command: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, env={**os.environ, **(env or {})}, capture_output=True, text=True, timeout=120
    )


def run_in_this_process(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> subprocess.CompletedProcess[str]:
    """Call main directly, which is faster than a new process and lets a test replace functions."""
    capsys.readouterr()  # drop what an earlier command printed
    exit_code = cli.main(arguments)
    printed = capsys.readouterr()
    return subprocess.CompletedProcess(arguments, exit_code, printed.out, printed.err)


def report_document(case: Case) -> dict[str, Any]:
    """Return the document scrimmage test --json prints for a hand-built report case."""
    report = runner.build_report(case.config, case.results, FOLDER, case.runner)  # type: ignore[arg-type]
    fields = runner.report_json(report)
    return cli.document(
        "test", report.code, "scrimmage.toml", report.every_message, VERSION, **fields
    )


def messages(document: dict[str, Any], name: str) -> list[str]:
    """Return the texts in one of the lists mistakes, notes, warnings and infra."""
    return [item["message"] for item in document[name]]


def model_env(fake: FakeOpenAI) -> dict[str, str]:
    return {"OPENAI_BASE_URL": fake.base_url, "OPENAI_API_KEY": "test"}


# --version, the start of main and entry.py


def test_version_prints_the_installed_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out == f"scrimmage {VERSION}\n"


def test_the_version_is_unknown_when_scrimmage_is_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def not_installed(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", not_installed)
    # installed() remembers its first answer, so call the function under its cache.
    assert versions.installed.__wrapped__() == "unknown"


@pytest.mark.parametrize("command", cli.EXITS)
def test_a_shortened_json_flag_is_a_usage_error(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main([command, "--jso"])
    assert stop.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "unrecognized arguments: --jso" in captured.err


@pytest.mark.slow
def test_python_dash_m_is_the_scrimmage_command(project: Project) -> None:
    arguments = ["check", "--json", str(project.toml)]
    by_name = run_process([SCRIMMAGE, *arguments])
    by_module = run_process([sys.executable, "-m", "scrimmage", *arguments])
    assert by_name.returncode == by_module.returncode == 0
    assert by_name.stdout == by_module.stdout


def test_the_entry_point_without_json_sets_no_signal_handler(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    monkeypatch.setattr(sys, "argv", ["scrimmage", "check", str(project.toml)])
    with pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 0
    assert "is valid" in capsys.readouterr().out
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


# Signals, in the order they can arrive


# Sends a signal when Python starts to import cli.py, before cli.py can handle any.
SIGNAL_WHILE_LOADING = """
import os, sys
from scrimmage import entry

class SendSignal:
    def find_spec(self, name, path, target=None):
        if name == "scrimmage.cli":
            os.kill(os.getpid(), int(sys.argv.pop()))

sys.meta_path.insert(0, SendSignal())
entry.main()
"""


@pytest.mark.parametrize("stop_signal", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.slow
def test_a_signal_while_scrimmage_loads_still_gives_one_document(
    stop_signal: signal.Signals, project: Project
) -> None:
    arguments = ["check", "--json", str(project.toml), str(int(stop_signal))]
    result = run_process([sys.executable, "-c", SIGNAL_WHILE_LOADING, *arguments])
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == [f"stopped by {stop_signal.name}"]


class SignalsWhenDeleted:
    """Sends both stop signals from __del__, where Python drops any exception a handler raises."""

    def __del__(self) -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.01)  # the handler runs here
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("command", "owner", "function", "message"),
    [
        ("check", config, "load", "stopped by SIGTERM"),
        ("test", config, "load", "stopped by SIGTERM"),
        ("test", Runner, "__init__", "stopped by SIGTERM"),
        ("test", runner, "ThreadPoolExecutor", "stopped by SIGTERM; every run was stopped"),
    ],
    ids=["check reads the file", "test reads the file", "runner is made", "runs start"],
)
@pytest.mark.slow
def test_a_signal_inside_a_del_still_stops_the_command(
    command: str,
    owner: object,
    function: str,
    message: str,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first signal is the one reported, and the second does no harm."""
    real_function = getattr(owner, function)

    def signals_after(*args: Any, **kwargs: Any) -> Any:
        result = real_function(*args, **kwargs)
        SignalsWhenDeleted()  # nothing keeps it, so Python deletes it at once
        return result

    monkeypatch.setattr(owner, function, signals_after)
    result = run_in_this_process([command, "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == [message]


def test_ctrl_c_outside_the_runs_is_still_one_document(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(path: Path) -> config.Config:
        raise KeyboardInterrupt

    monkeypatch.setattr(config, "load", interrupted)
    result = run_in_this_process(["test", "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == ["stopped by SIGINT"]


CALL_THEN_HANG = """
import time
from pathlib import Path
import openai

def answer(question):
    openai.OpenAI(max_retries=0).chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": question}]
    )
    Path("hanging").touch()
    time.sleep(600)
"""


def signal_a_running_test(
    command: list[str], project: Project, env: dict[str, str], stop_signal: signal.Signals
) -> subprocess.CompletedProcess[str]:
    """Start a test, send it a signal while its agent hangs, and return how it ended."""
    process = subprocess.Popen(
        command,
        env={**os.environ, **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # The agent writes this file when it hangs. A test that ended early never will.
        while not (project.root / "hanging").exists() and process.poll() is None:
            time.sleep(0.01)
        process.send_signal(stop_signal)
        output, errors = process.communicate(timeout=60)
    finally:
        process.kill()  # does nothing when the process has ended
        process.wait()
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


@pytest.mark.slow
def test_a_signal_during_a_run_still_prints_one_document(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    (project.root / "acme" / "call_then_hang.py").write_text(CALL_THEN_HANG)
    project.edit('"acme.agent:answer"', '"acme.call_then_hang:answer"\nruns = 1')
    env = model_env(fake_openai(["chat_answer"]))
    command = [SCRIMMAGE, "test", "--json", str(project.toml)]
    result = signal_a_running_test(command, project, env, signal.SIGINT)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == ["stopped by SIGINT; every run was stopped"]
    assert document["records"] is not None
    assert document["rows"] == []
    assert document["cost_usd"] > 0  # the call made before the signal is still counted


# Blocks the stop signals in the main thread, so the system must give them to another thread.
MAIN_THREAD_BLOCKED = """
import signal
from scrimmage import entry, runner
real_pool = runner.ThreadPoolExecutor

def pool_then_block(*args, **kwargs):
    pool = real_pool(*args, **kwargs)
    signal.pthread_sigmask(signal.SIG_BLOCK, entry.STOP_SIGNALS)
    return pool

runner.ThreadPoolExecutor = pool_then_block
entry.main()
"""


@pytest.mark.slow
def test_a_signal_on_another_thread_still_stops_the_runs(project: Project) -> None:
    project.edit('"acme.agent:answer"', '"acme.slow:hang"\nruns = 1\nmax_cost_usd = "none"')
    command = [sys.executable, "-c", MAIN_THREAD_BLOCKED, "test", "--json", str(project.toml)]
    result = signal_a_running_test(command, project, {}, signal.SIGTERM)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == ["stopped by SIGTERM; every run was stopped"]


# Sends both signals right after the document is printed, and again just before the exit.
SIGNALS_AFTER_THE_RESULT = """
import builtins, os, signal, sys
from scrimmage import cli
real_print = print

def send_signals():
    os.kill(os.getpid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGINT)

def print_then_signal(*args, **kwargs):
    real_print(*args, **kwargs)
    send_signals()

builtins.print = print_then_signal
exit_code = cli.main(process=True)
send_signals()
sys.exit(exit_code)
"""


@pytest.mark.slow
def test_a_signal_after_the_result_does_not_change_the_exit(project: Project) -> None:
    arguments = ["check", "--json", str(project.toml)]
    result = run_process([sys.executable, "-c", SIGNALS_AFTER_THE_RESULT, *arguments])
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 0
    assert document["infra"] == []


# One document for each exit code


@pytest.mark.parametrize(
    ("exit_code", "status", "setting", "expected_word", "replies"),
    [
        (0, "ok", "runs = 1", "shipped", ACME),
        (1, "failed", "runs = 1", "refunded", ACME),
        (2, "mistake", "bogus = 1", "shipped", []),
        (3, "infra", "runs = 1", "shipped", ["500:error_500"]),
    ],
    ids=["ok", "failed", "mistake", "infra"],
)
@pytest.mark.slow
def test_test_prints_one_document_for_each_exit_code(
    exit_code: int,
    status: str,
    setting: str,
    expected_word: str,
    replies: list[str],
    project: Project,
    fake_openai: Callable[..., FakeOpenAI],
) -> None:
    project.edit("[agent]\n", f"[agent]\n{setting}\n")
    project.edit('expect   = ["shipped"', f'expect   = ["{expected_word}"')
    env = model_env(fake_openai(replies))
    result = run_process([SCRIMMAGE, "test", "--json", str(project.toml)], env)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == exit_code
    assert document["status"] == status
    assert document["command"] == "test"
    assert document["scrimmage"] == VERSION
    assert document["config"] == str(project.toml)
    assert (document["infra"] != []) == (status == "infra")
    if status == "mistake":
        [mistake] = messages(document, "mistakes")
        assert "[agent] bogus is not a setting" in mistake


def test_check_lists_the_mistakes_in_the_file(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    project.edit("[agent]\n", "[agent]\nbogus = 1\n")
    result = run_in_this_process(["check", "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 2
    assert document["status"] == "mistake"
    assert document["command"] == "check"
    assert document["summary"] is None
    [mistake] = messages(document, "mistakes")
    assert "[agent] bogus is not a setting" in mistake


@pytest.mark.parametrize(("exit_code", "status"), [(0, "ok"), (2, "mistake"), (3, "infra")])
def test_show_prints_one_document_for_each_exit_code(
    exit_code: int,
    status: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, saved, _ = write_folder(tmp_path)
    if exit_code == 2:
        folder = tmp_path / "missing"
    if exit_code == 3:

        def broken(*args: object) -> None:
            raise RuntimeError("show broke")

        monkeypatch.setattr(show, "build", broken)
    result = run_in_this_process(["show", str(folder), "--json"], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == exit_code
    assert document["status"] == status
    assert document["command"] == "show"
    assert document["config"] == str(folder)
    if exit_code == 0:
        assert document["records"] == str(folder)
        assert document["result"]["rows"] == saved["rows"]
        assert len(document["runs"]) == 2
    else:
        assert document["result"] is None
        assert document["runs"] == []
    assert (document["infra"] != []) == (status == "infra")


@pytest.mark.parametrize("command", ["test", "check", "record"])
def test_a_crash_while_reading_the_file_is_exit_3_with_or_without_json(
    command: str,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(path: Path) -> config.Config:
        raise RuntimeError("the reader broke")

    monkeypatch.setattr(config, "load", broken)
    message = f"infrastructure error in scrimmage {command}: RuntimeError('the reader broke')"
    result = run_in_this_process([command, str(project.toml)], capsys)
    assert result.returncode == 3
    assert result.stderr == f"scrimmage: {message}\n"
    assert result.stdout.endswith("nothing was run\n")

    result = run_in_this_process([command, "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    assert messages(document, "infra") == [message]


@pytest.mark.parametrize("function", ["Runner.run_all", "build_report"])
def test_a_failure_of_scrimmage_itself_is_still_one_document(
    function: str,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*args: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(Runner, "run_all", lambda self: [])  # no agent is started
    monkeypatch.setattr(f"scrimmage.runner.{function}", broken)
    result = run_in_this_process(["test", "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    [failure] = messages(document, "infra")
    assert "no space left on device" in failure
    # The test had started, so the document still says where its records are.
    assert document["records"].startswith(str(project.root / "scrimmage-runs"))
    assert (document["tests"], document["budget_usd"], document["cost_usd"]) == (1, 5.0, 0.0)


def test_a_document_that_cannot_be_written_still_gives_one(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Runner, "run_all", lambda self: [])
    monkeypatch.setattr(runner, "report_json", lambda report: {"rows": object()})
    result = run_in_this_process(["test", "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 3
    [failure] = messages(document, "infra")
    assert "could not write its document: TypeError" in failure


# The schema


def enums(schema: Any, path: str = "") -> dict[str, set[str]]:
    """Return every enum in a schema by its path, such as row.result."""
    found: dict[str, set[str]] = {}
    if isinstance(schema, list):
        for item in schema:
            found.update(enums(item, path))
    elif isinstance(schema, dict):
        for key, value in schema.items():
            if key == "enum":
                found[path] = set(value)
            elif key in ("$defs", "properties", "items", "anyOf", "allOf"):
                found.update(enums(value, path))
            else:
                found.update(enums(value, f"{path}.{key}".lstrip(".")))
    return found


def test_each_enum_lists_every_value_the_code_gives() -> None:
    expected = {
        "envelope.command": cli.EXITS,
        "row.result": judge.VERDICTS,
        "row.broken.kind": judge.KINDS,
        "row.findings.kind": findings.KINDS,
        "run.judged": judge.RUN_VERDICTS,
        "outcome": outcomes.OUTCOMES,
        "test.stopped_by": [*runner.STOPPED_BY, results.STOPPED_BY_SIGNAL],
        "record.stopped_by": runner.STOPPED_BY,
        "init.tools.found_by": init.FOUND_BY,
        "init.adapter_tools.found_by": init.FOUND_BY,
        "init.model_hosts.found_by": init.FOUND_BY,
        "init.unresolved.problem": init.PROBLEMS,
        "removal.rule": [capture.PATTERN, capture.KEY_NAME],
        "skipped_call.code": record.SKIPPED_CODES,
        "manual_call.code": [*record.MANUAL_CODES, *record.RETIRED_CODES],
        "miss.reason": ["arguments", "request", "no_mock", "unreadable"],
        "miss.action": ["real", "refused"],
        "timeline_line.action": show.ACTIONS,
        "suggestion.code": suggest.CODES,
        "compare_row.before.result": judge.VERDICTS,
        "compare_row.after.result": judge.VERDICTS,
        "compare_row.change": compare.CHANGES,
        "compare_row.findings_changed.kind": findings.KINDS,
    }
    for command, exit_codes in cli.EXITS.items():
        expected[f"{command}.command"] = [command]
        expected[f"{command}.status"] = [cli.STATUS[code] for code in exit_codes]
    assert enums(CLI_SCHEMA) == {path: set(values) for path, values in expected.items()}


@pytest.mark.parametrize(
    ("module", "pattern", "listed"),
    [
        (runner, r'outcome = "(.+?)"', outcomes.OUTCOMES),
        (runner, r'stopped_by = .*?"(.+?)"', runner.STOPPED_BY),
        (judge, r'Broken\("(.+?)"', judge.KINDS),
    ],
    ids=["outcome", "stopped_by", "broken rule"],
)
def test_the_code_gives_no_value_missing_from_its_list(
    module: Any, pattern: str, listed: tuple[str, ...]
) -> None:
    """The test above trusts these lists, so look for a value written straight into the code."""
    written = re.findall(pattern, Path(module.__file__).read_text())
    assert set(written) <= set(listed)


def test_the_shipped_schema_takes_what_a_later_release_adds() -> None:
    document = report_document(CASES["passing"]())
    for addition in (
        {"trace": "a new field"},
        {"status": "a new status"},
        {"notes": [{"message": "a note", "code": "a new field in a message"}]},
        {"command": "a new command"},
    ):
        later = {**document, **addition}
        assert SHIPPED.is_valid(later), addition
        assert not CLOSED.is_valid(later), addition


def test_a_suggestions_evidence_item_is_a_record_line_or_the_summary() -> None:
    schema = CLI_SCHEMA["$defs"]["suggestion"]["properties"]["evidence"]
    evidence = jsonschema.Draft202012Validator(schema)
    for item in ({"seq": 3, "proc": "main"}, {"summary": True}):
        assert evidence.is_valid([item]), item
    for item in ({}, {"seq": 3}, {"proc": "main"}, {"summary": True, "seq": 3}):
        assert not evidence.is_valid([item]), item


def test_a_record_document_always_has_its_main_fields() -> None:
    """A reader counts on these fields, so the schema must keep requiring them."""
    shared = ["v", "scrimmage", "command", "exit", "status", "config"]
    lists = ["mistakes", "notes", "warnings", "infra"]
    schemas = CLI_SCHEMA["$defs"]
    assert set(schemas["record"]["required"]) == {
        *shared, "out", "records", "cost_usd", "numbers", "tests", *lists
    }  # fmt: skip
    assert set(schemas["record_test"]["required"]) == {
        "test", "run", "outcome", "written", "kept", "skipped", "manual"
    }  # fmt: skip
    assert set(schemas["written_mock"]["required"]) == {
        "call", "method", "path", "calls", "removed"
    }  # fmt: skip


def test_the_result_file_and_the_comparison_fit_the_schema(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Runner, "one", lambda self, row: None)  # no agent is started
    result = run_in_this_process(["test", "--json", str(project.toml)], capsys)
    first = json.loads(result.stdout)
    validate(json.loads(Path(first["result_file"]).read_text()))

    compare_with_first = ["--json", "--compare", first["records"]]
    result = run_in_this_process(["test", str(project.toml), *compare_with_first], capsys)
    second = json.loads(result.stdout)
    validate(second)
    assert second["compare"]["earlier"] == first["records"]

    # No agent ran, so write the run record that show needs.
    folder = Path(second["records"])
    faulted_run(folder, real_id(folder.name), "order-status", "baseline")
    result = run_in_this_process(["show", str(folder), *compare_with_first], capsys)
    shown = json.loads(result.stdout)
    validate(shown)
    assert shown["compare"]["rows_compared"] == len(second["rows"])


# What scrimmage test --json says about its rows and runs


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_json_says_what_the_text_says(name: str) -> None:
    """The golden file holds the exit code and the text scrimmage test prints for the case."""
    first_line, *text = (GOLDEN / f"{name}.txt").read_text().splitlines()
    document = report_document(CASES[name]())
    validate(document)
    assert first_line == f"exit {document['exit']}"
    rows = document["rows"]
    names = [f"{row['test']} {row['row']}" for row in rows]
    table = render.table_lines([render.HEAD, *(render.row_cells(row) for row in rows)], names)
    start = text.index(table[0])
    assert text[start : start + len(table)] == table
    cost = [line.startswith("model calls cost") for line in text].index(True)
    assert text[cost].startswith(f"model calls cost ${document['cost_usd']:.4f} of ")
    # The messages are printed above the table and below the cost.
    printed = text[1:start] + text[cost + 1 :]
    prefixes = {
        "mistakes": "test mistake: ",
        "notes": "note: ",
        "warnings": "warning: ",
        "infra": "infrastructure error: ",
    }
    for key, prefix in prefixes.items():
        listed = [prefix + message for message in messages(document, key)]
        assert listed == [line for line in printed if line.startswith(prefix)]
    assert all(line.startswith(tuple(prefixes.values())) for line in printed)


def test_the_table_does_not_round_a_rounded_number() -> None:
    """The JSON rounds rate and range to 4 places, so the table must use the counts instead."""
    row = {
        "test": "t", "row": "baseline", "fault": None, "runs": 16, "fired": None, "done": 16,
        "passed": 2, "judged": 16, "rate": 0.125, "range": [0.035, 0.3602], "tools": 0.0,
        "cost_usd": 0.0, "result": "fail",
    }  # fmt: skip
    # The low end is 0.03496, which is 3%. Rounded first to 0.0350 it would print as 4%.
    printed = dict(zip(render.HEAD, render.row_cells(row), strict=True))
    assert (printed["rate"], printed["range"]) == ("12%", "3-36%")


def test_a_row_carries_its_runs_and_the_rules_they_broke() -> None:
    document = report_document(CASES["failing"]())
    assert document["records"] == str(FOLDER)
    baseline, fault = document["rows"]
    assert (baseline["result"], baseline["pass_rate"]) == ("fail", 1.0)
    assert (baseline["rate"], baseline["range"]) == (0.3333, [0.0615, 0.7923])
    first_rule, *_ = baseline["broken"]
    assert first_rule == {
        "kind": "expect",
        "text": 'expect "shipped" not found',
        "runs": ["run-baseline-1"],
    }
    first_run, _, _ = baseline["run_details"]
    assert first_run == {
        "run": "run-baseline-0",
        "outcome": "answered",
        "fault_fired": None,
        "judged": "pass",
        "left_out": None,
        "cost_usd": 0.00012,
        "answer_preview": "It shipped, and arrives on Oct 30.",
        "mock_miss_count": 0,
        "writes_after_failed_read": None,
        "writes_touching_other_data": None,
        "write_check_skipped": None,
        "control_busy": None,
        "control_p99_ms": None,
    }
    # A fault row has no rate when its baseline failed.
    assert (fault["result"], fault["judged"]) == ("baseline failed", 3)
    assert (fault["rate"], fault["range"]) == (None, None)


def test_a_fault_row_says_which_fault_it_injected() -> None:
    document = report_document(CASES["notes_and_warnings"]())
    baseline, fault = document["rows"]
    assert baseline["fault"] is None
    assert fault["fault"] == {
        "call": "model",
        "do": "status 429",
        "when": "first 2",
        "model": "gpt-4.1",
        "method": None,
        "path": None,
        "raises": None,
        "text": None,
        "find": None,
        "retry_after": None,
        "form": None,
        "tool": None,
        "expect": None,
        "forbid": ["Oct 30"],
        "pass_rate": None,
    }


def test_the_most_broken_rule_comes_first() -> None:
    [row] = report_document(CASES["most_broken"]())["rows"]
    assert [(rule["text"], rule["runs"]) for rule in row["broken"]] == [
        ('expect "shipped" not found', ["run-baseline-1", "run-baseline-2"]),
        ('expect "Oct 30" or "October 30" not found', ["run-baseline-0"]),
    ]


def test_an_answer_preview_is_cut_and_has_no_secret() -> None:
    case = CASES["passing"]()
    first, second, *_ = case.results
    secret = "sk-" + "a1b2c3d4" * 3
    first.answer = f"key {secret} " + "x" * 400
    second.answer = "password=C:\\new2zz shipped"  # a backslash, not a new line
    baseline, _fault = report_document(case)["rows"]
    previews = {run["run"]: run["answer_preview"] for run in baseline["run_details"]}
    assert secret not in previews[first.run]
    assert len(previews[first.run]) == 200
    assert previews[second.run] == "[secret removed] shipped"


def test_ungated_requests_are_in_notices_and_change_no_result() -> None:
    case = CASES["passing"]()
    before = report_document(case)
    assert before["notices"] == []
    request = {"notice": "ungated", "library": "requests", "host": "api.acme.com"}
    for result in case.results[:2]:
        result.notices = [{**request, "method": "POST"}, {**request, "method": "GET"}]
    after = report_document(case)
    validate(after)
    assert after["notices"] == [
        {
            "kind": "ungated",
            "library": "requests",
            "host": "api.acme.com",
            "methods": ["GET", "POST"],
            "runs": 2,
        }
    ]
    [warning] = messages(after, "warnings")
    assert "around the gate" in warning
    assert (after["exit"], after["rows"]) == (before["exit"], before["rows"])


@pytest.mark.slow
def test_the_tool_star_line_is_the_first_warning_end_to_end(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit('real     = ["tool:check_inventory"]', 'real     = ["tool:*"]\nruns = 1')
    env = model_env(fake_openai(ACME))
    result = run_process([SCRIMMAGE, "test", "--json", str(project.toml)], env)
    first_warning, *_ = messages(json.loads(result.stdout), "warnings")
    assert first_warning == runner.TOOL_STAR_LINE


# Mock misses, which are calls that had a mock on their label and matched none


class OrdersSystem(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.rfile.readline()
        self.wfile.write(b"shipped, Oct 30")


@pytest.fixture
def orders_system() -> Iterator[str]:
    """Run the real orders system that the example's get_order tool asks. Return its address."""
    with socketserver.TCPServer(("127.0.0.1", 0), OrdersSystem) as server:
        threading.Thread(target=server.serve_forever).start()
        yield f"127.0.0.1:{server.server_address[1]}"
        server.shutdown()


@pytest.mark.parametrize(
    ("real_tool", "action", "exit_code", "replies"),
    [
        ("get_order", "real", 0, ACME),
        # A refused call stops the agent, so it never asks the model again.
        ("check_inventory", "refused", 2, ["acme_get_order"]),
    ],
    ids=["listed under real", "not listed"],
)
@pytest.mark.slow
def test_a_miss_runs_for_real_only_when_the_tool_is_listed(
    real_tool: str,
    action: str,
    exit_code: int,
    replies: list[str],
    project: Project,
    fake_openai: Callable[..., FakeOpenAI],
    orders_system: str,
) -> None:
    """The agent asks for order 1234, and the only mock is for order 5678."""
    project.edit(EXAMPLE_FAULT, "")
    project.edit(
        'call    = "tool:get_order"\n', 'call    = "tool:get_order"\nargs = {order_id = "5678"}\n'
    )
    project.edit('real     = ["tool:check_inventory"]', f'real = ["tool:{real_tool}"]\nruns = 1')
    env = {**model_env(fake_openai(replies)), "ACME_ORDERS": orders_system}
    result = run_process([SCRIMMAGE, "test", "--json", str(project.toml)], env)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == exit_code
    [miss] = document["mock_misses"]
    assert (miss["call"], miss["reason"], miss["action"]) == ("tool:get_order", "arguments", action)
    assert miss["seen"] == '{"order_id": "1234"}'
    assert miss["nearest"]["args"] == '{"order_id": "5678"}'
    assert miss["nearest"]["differs"] == ["order_id"]
    assert document["mock_misses_left_out"] == 0
    [warning] = [text for text in messages(document, "warnings") if "matched no mock" in text]
    assert miss["seen"] in warning and miss["nearest"]["args"] in warning
    assert "1234" not in " ".join(messages(document, "mistakes"))


def make_miss(seen: str, call: str = "tool:get_order", action: str = "real") -> dict[str, object]:
    return {
        "call": call,
        "action": action,
        "reason": "arguments",
        "seen": seen,
        "method": None,
        "path": None,
        "nearest": {
            "mock": 0,
            "args": '{"order_id": "2"}',
            "method": None,
            "path": None,
            "differs": ["order_id"],
            "differs_left_out": 0,
        },
    }


def test_equal_misses_are_one_entry_that_counts_its_runs() -> None:
    case = CASES["passing"]()
    before = report_document(case)
    first, second, third, *_ = case.results
    first.misses = [make_miss("order 1"), make_miss("order 3")]
    second.misses = [make_miss("order 1"), make_miss("order 1")]
    third.misses = [make_miss("order 1", call="tool:get_stock")]
    after = report_document(case)
    validate(after)
    misses = after["mock_misses"]
    assert {(miss["call"], miss["seen"]): miss["runs"] for miss in misses} == {
        ("tool:get_order", "order 1"): 2,  # twice in one run counts as one run
        ("tool:get_order", "order 3"): 1,
        ("tool:get_stock", "order 1"): 1,
    }
    # A miss names the first run that made it, and counts the mocks from 1 as a person does.
    assert [miss["run"] for miss in misses] == [first.run, first.run, third.run]
    assert {miss["nearest"]["mock"] for miss in misses} == {1}
    # The row and each run count every miss. Nothing else about the result changes.
    baseline, _fault = after["rows"]
    assert baseline["mock_miss_count"] == 5
    assert [run["mock_miss_count"] for run in baseline["run_details"]] == [2, 2, 1]
    assert after["exit"] == before["exit"]
    for row in [*before["rows"], *after["rows"]]:
        del row["mock_miss_count"], row["run_details"]
    assert after["rows"] == before["rows"]
    # The schema refuses a miss without its other fields.
    assert not SHIPPED.is_valid({**after, "mock_misses": [{"call": "tool:get_order"}]})


def test_a_long_miss_list_is_cut_and_keeps_the_real_calls_first() -> None:
    case = CASES["passing"]()
    refused = [make_miss(f"refused {i}", action="refused") for i in range(150)]
    real = [make_miss(f"real {i}") for i in range(60)]
    first, *_ = case.results
    first.misses = [*refused, *real]
    document = report_document(case)
    actions = [miss["action"] for miss in document["mock_misses"]]
    assert actions == ["real"] * 60 + ["refused"] * 140
    assert document["mock_misses_left_out"] == 10
    warnings = messages(document, "warnings")
    assert sum("matched no mock" in warning for warning in warnings) == 20
    assert any("and 190 more; see --json" in warning for warning in warnings)


# What scrimmage check --json says, and the budget


def test_check_summarizes_the_file(project: Project, capsys: pytest.CaptureFixture[str]) -> None:
    project.edit('real     = ["tool:check_inventory"]', 'real = ["tool:check_inventory", "tool:*"]')
    project.edit("[agent]\n", "[agent]\nruns = 3\n")
    second_test = '[[test]]\nname = "second"\nquestion = "q"\nexpect = ["x"]\n\n'
    project.edit("[[test]]\n", second_test + "[[test]]\n")
    shipped_prices = [
        {
            "source": "the shipped prices.toml",
            "provider": provider,
            "as_of": section.as_of,
            "models": len(section.models),
        }
        for provider, section in prices.shipped().sections
    ]
    result = run_in_this_process(["check", "--json", str(project.toml)], capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 0
    assert document["summary"] == {
        "tests": 2,
        "rows": 3,  # a baseline for each test, and one fault
        "runs": 9,
        "tools": 4,
        "budget_usd": 5.0,
        "real": ["tool:check_inventory", "tool:*"],
        "entry": {"kind": "function", "value": "acme.agent:answer"},
        "prices": {},
        "service_tier": None,
        "price_sources": shipped_prices,
    }
    # The same file with a command for the agent, no real tools and a price of its own.
    project.edit(
        'function = "acme.agent:answer"', f"command = '{sys.executable} \"my bot.py\" {{question}}'"
    )
    (project.root / "my bot.py").touch()
    project.edit('real = ["tool:check_inventory", "tool:*"]', "real = []")
    own_price = "[agent.prices]\ngpt-4o-mini = {input = 0, output = 0.6}\n\n"
    project.edit(second_test, own_price + second_test)
    result = run_in_this_process(["check", "--json", str(project.toml)], capsys)
    document = json.loads(result.stdout)
    validate(document)
    summary = document["summary"]
    command = f"{sys.executable} 'my bot.py' '{{question}}'"  # quoted as a shell needs it
    assert summary["entry"] == {"kind": "command", "value": command}
    assert summary["real"] == []
    assert summary["prices"] == {
        "gpt-4o-mini": {
            "input": 0,
            "output": 0.6,
            "cached_input": None,
            "cache_write_30m": None,
            "cache_write_12h": None,
            "cache_write_5m": None,
            "cache_write_1h": None,
        }
    }
    own_source = {"source": "[agent.prices]", "provider": None, "as_of": None, "models": 1}
    assert summary["price_sources"] == [own_source, *shipped_prices]


@pytest.mark.slow
def test_the_files_cap_is_the_cap_the_report_and_record_name(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit("[agent]\n", "[agent]\nruns = 1\nmax_cost_usd = 0.5\n")
    text = project.test(fake_openai(ACME))
    assert text.code == 0
    assert "of a budget of $0.5" in text.out
    assert "result.json" not in text.out + text.err  # only the JSON names the file

    arguments = ["record", "--json", "--runs", "2", str(project.toml)]
    result = run_in_this_process(arguments, project.capsys)
    assert result.stderr == ""
    document = json.loads(result.stdout)
    validate(document)
    assert result.returncode == document["exit"] == 0
    assert document["budget_usd"] == 0.5
    real_calls = "2 runs of each of 1 test; each calls these for real: tool:check_inventory"
    assert real_calls in messages(document, "notes")
