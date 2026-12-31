"""Tests of scrimmage show, through main as a user types it."""

import re
import shutil
from pathlib import Path

import pytest

from scrimmage import cli, config, records
from scrimmage.runner import Run
from scrimmage.spans import NEVER_ENDED, TOOL_ARGUMENTS, TOOL_KIND, TOOL_NAME, Span

PROGRAMS = Path(__file__).parent / "programs"


def run_program(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run scrimmage test on a copy of a program, and stay in its folder."""
    monkeypatch.chdir(shutil.copytree(PROGRAMS / name, tmp_path / name))
    cli.main(["test"])


def hide_times(text: str) -> str:
    """Replace each time, duration and trace id by zeros, because they change with every run."""
    text = re.sub(r"[0-9a-f]{32}", "0" * 32, text)
    text = re.sub(r"\d{4}-\d\d-\d\dT", "0000-00-00T", text)
    text = re.sub(r"\d\d:\d\d:\d\d\.\d{3}", "00:00:00.000", text)
    return re.sub(r"\d+\.\d+s", "0.000s", text)


def test_show_prints_a_run_step_by_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_program("payment_retry", tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["show", "payment-retry-without-status-check"]) == 0
    call = (
        "00:00:00.000Z  tools:charge_card(order_id='1002') "
        "raised TimeoutError: tools:charge_card timed out (fault, 0.000s)\n"
    )
    assert hide_times(capsys.readouterr().out) == (
        "FAIL payment-retry-without-status-check run 1\n"
        "started   0000-00-00T00:00:00.000Z\n"
        "duration  0.000s\n"
        f"trace     {'0' * 32}\n"
        'input     {"order_id": "1002", "check_status": false}\n'
        "\n"
        f"{call}{call}"
        "\n"
        "answer    Order 1002 is paid.\n"
        "failure   tools:charge_card: expected 1 call, actual 2 calls\n"
        "failure   checks:charged_exactly_once: expected True, actual False\n"
    )


def test_show_chooses_the_first_failed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_program("intermittent_failure", tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["show", "all-passes-required"]) == 0
    first_failed = capsys.readouterr().out
    assert first_failed.startswith("FAIL all-passes-required run 2\n")
    [log] = re.findall("log       (.*)", first_failed)
    assert "no response from the model" in Path(log).read_text()
    assert cli.main(["show", "all-passes-required", "5"]) == 0
    assert capsys.readouterr().out.startswith("PASS all-passes-required run 5\n")


def test_show_explains_what_it_cannot_find(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["show", "order-status"]) == 2
    assert capsys.readouterr().err == "scrimmage-runs: no saved runs\n"
    run_program("text_response", tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["show", "order-statu"]) == 2
    assert cli.main(["show", "refund"]) == 2
    assert cli.main(["show", "order-status", "2"]) == 2
    assert capsys.readouterr().err == (
        "order-statu: unknown test, did you mean order-status?\n"
        "refund: unknown test\n"
        "order-status: no run 2, runs: 1\n"
    )


def test_show_reads_the_newest_runs_or_the_given_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = config.load(PROGRAMS / "text_response/scrimmage.toml")
    [test, _] = settings.tests
    step = Span("t", "a", "b", None, 1_250_000_000, 1_500_000_000, {}, error=NEVER_ENDED)
    step.attributes.update({TOOL_NAME: "a:b", TOOL_KIND: "real", TOOL_ARGUMENTS: "{}"})
    for time, answer in [("2026-01-01", "old"), ("2026-01-02", "new"), ("2026-01-03", None)]:
        folder = tmp_path / "scrimmage-runs" / time
        folder.mkdir(parents=True)
        for number in (1, 2, 10) if answer else ():  # the last one stopped before its first run
            run = Run(f"{answer} {number}", None, [step], end_ns=1_500_000_000, trace_id="a")
            records.save_run(settings, test, number, run, [], folder / "no.log")
    monkeypatch.chdir(tmp_path)
    cli.main(["show", "order-status"])
    output = capsys.readouterr().out
    assert "answer    new 1\n" in output
    assert "00:00:01.250Z  a:b never ended (0.250s)\n" in output
    cli.main(["show", "order-status", "11"])
    assert capsys.readouterr().err == "order-status: no run 11, runs: 3\n"
    cli.main(["show", "order-status", "10", "--dir", "scrimmage-runs/2026-01-01"])
    assert "answer    old 10\n" in capsys.readouterr().out


def test_the_runs_can_be_saved_in_another_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(shutil.copytree(PROGRAMS / "text_response", tmp_path / "program"))
    assert cli.main(["test", "--dir", "build/agent-runs"]) == 0
    assert "\nDetails: build/agent-runs/2" in capsys.readouterr().out
    assert not Path("scrimmage-runs").exists()
    assert cli.main(["show", "order-status", "--dir", "build/agent-runs"]) == 0
    assert capsys.readouterr().out.startswith("PASS order-status run 1\n")
