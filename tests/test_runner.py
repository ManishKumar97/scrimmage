"""Tests of runner.py. Each one runs a small program from the folder programs.

The programs are not agents. They show the ways a function can take input and give a result.
"""

import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scrimmage import config
from scrimmage.runner import Run, clean_log, run_agent
from scrimmage.spans import NEVER_ENDED, ToolCall, ToolKind, read_tool_calls

PROGRAMS = Path(__file__).parent / "programs"


def run_all(program: str) -> list[Run]:
    """Run every test in the scrimmage.toml of a program."""
    settings = config.load(PROGRAMS / program / "scrimmage.toml")
    with tempfile.TemporaryDirectory() as folder:
        return [run_agent(settings, test, Path(folder, "run.log")) for test in settings.tests]


def test_a_text_comes_back() -> None:
    assert run_all("text_response") == [
        Run("Order 1234 is shipped.", error=None),
        Run("Which order do you mean?", error=None),
    ]


def test_a_function_can_take_arguments_and_return_a_table() -> None:
    result = {"ticket": 42, "answer_in_hours": 1}
    assert run_all("keyword_arguments") == [Run(result, error=None)]


def test_a_function_can_take_and_return_nothing_and_each_run_starts_fresh() -> None:
    assert run_all("no_input") == [Run(None, error=None), Run(None, error=None)]


def test_a_function_can_be_async_and_return_an_object() -> None:
    result = "Report(topic='Python', pages=['Python for beginners'])"
    assert run_all("async_agent") == [Run(result, error=None)]


def test_an_error_comes_back_as_text() -> None:
    assert run_all("agent_error") == [Run(None, "RuntimeError: no database")] * 2


def test_a_process_that_ends_early_says_so() -> None:
    error = "process exited with code 3"
    assert run_all("process_exit") == [Run(None, error)] * 2


def test_each_call_of_a_named_tool_is_recorded() -> None:
    [run] = run_all("tool_calls")
    assert run.result == "shipped"
    email = {"to": "ada@example.com", "text": "We could not charge you."}
    order = {"id": "1234", "status": "shipped"}
    closed = "ConnectionError: the bank is closed"
    assert read_tool_calls(run.spans) == [
        ToolCall("tools:get_order", ToolKind.REAL, {"order_id": "1234"}, result=order),
        ToolCall("tools:charge", ToolKind.REAL, {"order_id": "1234"}, error=closed),
        ToolCall("tools:send_email", ToolKind.REAL, email, result="sent"),
    ]


def test_a_mock_or_a_fault_answers_in_place_of_the_tool() -> None:
    mocks, other_order, timeout, error = run_all("mocks_and_faults")
    assert mocks.result == ["a mocked order", "a mocked email"]
    assert [call.kind for call in read_tool_calls(mocks.spans)] == [ToolKind.MOCK, ToolKind.MOCK]

    # The mock is only for order 1234. The real tool must not run for another order.
    assert other_order.error == ("LookupError: no mock for tools:get_order(order_id='5678')")

    assert timeout.result == ["TimeoutError: tools:get_order timed out", "a mocked email"]
    assert error.result == ["RuntimeError: tools:get_order failed", "a real email"]
    assert [call.kind for call in read_tool_calls(timeout.spans)] == [ToolKind.FAULT, ToolKind.MOCK]


def test_verify_gets_the_very_answer_and_the_real_tools() -> None:
    of_object, of_table, of_nothing, _, _ = run_all("verify_function")
    for run in (of_object, of_table, of_nothing):
        assert run.verify_error is None
        assert run.verify_result is True
        assert len(run.spans) == 1  # only the call of the agent, not the one of verify


def test_a_verify_that_fails_does_not_hide_the_run() -> None:
    _, _, _, fails, ends = run_all("verify_function")
    assert (fails.error, fails.verify_error) == (None, "OSError: no file")
    assert (ends.error, ends.verify_error) == (None, "SystemExit: 3")
    assert len(ends.spans) == 1


def wait_until_stopped(pid: int) -> bool:
    """True when the process ends within five seconds. Z is one that ended a moment ago."""
    for _ in range(50):
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
        )
        if state.stdout.strip()[:1] in ("", "Z"):
            return True
        time.sleep(0.1)
    return False


def test_a_run_that_takes_too_long_is_stopped_with_all_its_processes(tmp_path: Path) -> None:
    folder = shutil.copytree(PROGRAMS / "slow_response", tmp_path / "slow_response")
    settings = config.load(folder / "scrimmage.toml")
    run = run_agent(settings, settings.tests[0], folder / "run.log")
    assert run == Run(None, "timed out after 2s", run.spans)
    assert 2 <= (run.end_ns - run.start_ns) / 1e9 < 5
    [span] = run.spans
    assert (span.name, span.error) == ("execute_tool program:ask_model", NEVER_ENDED)
    assert span.end_ns == run.end_ns
    assert (folder / "run.log").read_text() == "key <MODEL_API_KEY>\n"
    assert wait_until_stopped(int((folder / "child.pid").read_text()))


def test_ctrl_c_stops_all_processes_of_the_run(tmp_path: Path) -> None:
    folder = shutil.copytree(PROGRAMS / "slow_response", tmp_path / "slow_response")
    file = folder / "scrimmage.toml"
    file.write_text(file.read_text().replace("timeout_seconds = 2", "timeout_seconds = 60"))
    command = [sys.executable, "-m", "scrimmage", "test", str(file)]
    # A shell makes a command with & ignore Ctrl+C, and scrimmage would inherit that from pytest.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    scrimmage = subprocess.Popen(command, stderr=subprocess.DEVNULL)
    pid_file = folder / "child.pid"
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        time.sleep(0.1)
    scrimmage.send_signal(signal.SIGINT)  # what the terminal sends for Ctrl+C
    scrimmage.wait(timeout=10)
    assert wait_until_stopped(int(pid_file.read_text()))
    [log] = folder.glob("scrimmage-runs/*/*-run-1.log")
    assert log.read_text() == "key <MODEL_API_KEY>\n"


def test_the_log_keeps_what_the_agent_printed_as_it_is(tmp_path: Path) -> None:
    """A progress bar uses a carriage return, and a tool can print bytes that are not text."""
    log = tmp_path / "run.log"
    log.write_bytes(b"10%\r20%\r\n\xff key-1234567890")
    clean_log(log, {"key-1234567890": "MODEL_API_KEY"})
    assert log.read_bytes() == b"10%\r20%\r\n\xff <MODEL_API_KEY>"


def test_the_customers_own_spans_are_in_the_trace_of_the_run() -> None:
    first, second = run_all("trace_id")
    for run in (first, second):
        assert (run.result["span"], run.result["environment"]) == (run.trace_id, run.trace_id)
    assert first.trace_id != second.trace_id
    [call] = first.spans
    assert (call.trace_id, call.parent_id) == (first.trace_id, first.result["span_id"])
