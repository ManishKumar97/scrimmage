"""Tests of records.py, the files that each run leaves behind."""

import json
import re
import shutil
from pathlib import Path

import pytest

from scrimmage import cli, config, records, spans

PROGRAMS = Path(__file__).parent / "programs"


def run_program(name: str, tmp_path: Path) -> Path:
    """Run scrimmage test on a copy of a program and return the folder of its runs."""
    shutil.copytree(PROGRAMS / name, tmp_path / name)
    cli.main(["test", str(tmp_path / name / "scrimmage.toml")])
    [folder] = (tmp_path / name / "scrimmage-runs").glob("2*")
    return folder


def test_a_run_is_saved_as_an_opentelemetry_trace(tmp_path: Path) -> None:
    """The names of the fields and attributes are those of the standard OTLP JSON."""
    folder = run_program("payment_retry", tmp_path)
    assert sorted(file.name for file in folder.iterdir()) == [".gitignore", "traces.jsonl"]
    _, line = (folder / "traces.jsonl").read_text().splitlines()
    [resource] = json.loads(line)["resourceSpans"]
    service = {"key": "service.name", "value": {"stringValue": "scrimmage"}}
    assert resource["resource"] == {"attributes": [service]}
    [scope] = resource["scopeSpans"]
    assert scope["scope"] == {"name": "scrimmage"}
    run, *calls = scope["spans"]

    trace_id, run_id = run.pop("traceId"), run.pop("spanId")
    assert re.fullmatch("[0-9a-f]{32}", trace_id)
    assert re.fullmatch("[0-9a-f]{16}", run_id)
    start, end = int(run.pop("startTimeUnixNano")), int(run.pop("endTimeUnixNano"))
    failure = "tools:charge_card: expected 1 call, actual 2 calls"
    failures = [failure, "checks:charged_exactly_once: expected True, actual False"]
    order = '{\\"order_id\\": \\"1002\\", \\"check_status\\": false}'
    answer = "Order 1002 is paid."
    message = '[{{"role": "{}", "parts": [{{"type": "text", "content": "{}"}}]}}]'
    assert run == {
        "name": "invoke_agent program:process_payment",
        "kind": 1,
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
            {"key": "gen_ai.agent.name", "value": {"stringValue": "program:process_payment"}},
            {
                "key": "test.case.name",
                "value": {"stringValue": "payment-retry-without-status-check"},
            },
            {"key": "test.case.result.status", "value": {"stringValue": "fail"}},
            {"key": "scrimmage.run", "value": {"intValue": "1"}},
            {
                "key": "gen_ai.input.messages",
                "value": {"stringValue": message.format("user", order)},
            },
            {
                "key": "gen_ai.output.messages",
                "value": {"stringValue": message.format("assistant", answer)},
            },
            {
                "key": "scrimmage.failures",
                "value": {"arrayValue": {"values": [{"stringValue": f} for f in failures]}},
            },
            {"key": "error.type", "value": {"stringValue": "test_failed"}},
        ],
        "status": {"code": 2, "message": failure},
    }
    assert len(calls) == 2
    for call in calls:
        assert (call.pop("traceId"), call.pop("parentSpanId")) == (trace_id, run_id)
        assert call.pop("spanId") != run_id
        times = int(call.pop("startTimeUnixNano")), int(call.pop("endTimeUnixNano"))
        assert start < times[0] <= times[1] < end
        assert call == {
            "name": "execute_tool tools:charge_card",
            "kind": 1,
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "tools:charge_card"}},
                {"key": "scrimmage.tool.kind", "value": {"stringValue": "fault"}},
                {
                    "key": "gen_ai.tool.call.arguments",
                    "value": {"stringValue": '{"order_id": "1002"}'},
                },
                {"key": "error.type", "value": {"stringValue": "TimeoutError"}},
            ],
            "status": {"code": 2, "message": "TimeoutError: tools:charge_card timed out"},
        }


def test_the_output_of_the_agent_goes_to_the_log(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """The log has what the agent printed before it ended its process, and the screen has not."""
    folder = run_program("process_exit", tmp_path)
    assert (folder / "1-process-exit-first-run-run-1.log").read_text() == "Goodbye\n"
    assert "Goodbye" not in capfd.readouterr().out


def test_the_stack_trace_shows_only_the_code_of_the_customer(tmp_path: Path) -> None:
    folder = run_program("agent_error", tmp_path)
    program = folder.parent.parent / "program.py"
    assert (folder / "1-database-error-first-run-run-1.log").read_text() == (
        "Traceback (most recent call last):\n"
        f'  File "{program}", line 5, in answer\n'
        '    raise RuntimeError("no database")\n'
        "RuntimeError: no database\n"
    )


def test_git_ignores_the_runs(tmp_path: Path) -> None:
    folder = records.create_folder(tmp_path)
    assert (folder / ".gitignore").read_text() == "*\n"
    assert list(tmp_path.iterdir()) == [folder]  # nothing else changes in a folder of the customer


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("../../etc", "1--etc-run-7.log"),
        ("a/b: c?", "1-a-b-c--run-7.log"),
        ("Größe", "1-Größe-run-7.log"),
        ("x" * 300, "1-" + "x" * 50 + "-run-7.log"),
    ],
)
def test_a_test_name_becomes_a_safe_file_name(tmp_path: Path, name: str, expected: str) -> None:
    expect = config.Expect(answer_contains=[], calls=[], verify=None)
    test = config.Test(
        name, input=None, runs=1, min_passes=1, setup=None, mocks=[], faults=[], expect=expect
    )
    assert records.name_log(tmp_path, 1, test, 7) == tmp_path / expected


def test_no_file_and_no_line_shows_a_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://ada:db-0987654321@localhost/shop")
    folder = run_program("secret_output", tmp_path)
    output = capfd.readouterr()
    texts = [output.out, output.err, *(f.read_text() for f in folder.iterdir())]
    assert len(texts) == 6  # the screen has two, then .gitignore, the traces and two logs
    for text in texts:
        assert "pay-1234" not in text
        assert "db-0987" not in text
    [run] = records.read_runs(folder)["secret-in-answer"]
    hidden = "<PAYMENT_API_KEY> postgres://ada:<DATABASE_URL>@localhost/shop"
    assert records.read_message(run.span.attributes[spans.OUTPUT]) == "x" * 70 + hidden
    [call] = spans.read_tool_calls(run.steps)
    assert (call.args, call.result) == ({"key": hidden}, {hidden: hidden})
    assert hidden in (folder / "2-secret-in-error-run-1.log").read_text()


def test_a_failed_environment_setup_shows_no_secret(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = shutil.copytree(PROGRAMS / "secret_output", tmp_path / "secret_output")
    file = folder / "scrimmage.toml"
    file.write_text(file.read_text() + '[environment]\nsetup = "program:fail_in_setup"\n')
    assert cli.main(["test", str(file)]) == 2
    [log] = folder.glob("scrimmage-runs/*/environment-setup.log")
    for text in (capfd.readouterr().err, log.read_text()):
        assert "ValueError: wrong key <PAYMENT_API_KEY>" in text
