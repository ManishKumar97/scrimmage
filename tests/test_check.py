"""scrimmage check validates scrimmage.toml and runs nothing."""

import subprocess
from pathlib import Path

import pytest

from config_cases import BAD, GOOD
from conftest import Project
from scrimmage import cli, config, control, prices, runner
from scrimmage.outcomes import INFRA, MISTAKE, OK, plural

pytestmark = pytest.mark.usefixtures("signals_kept")

ONE_PROBLEM = "scrimmage check: 1 problem; nothing was run\n"


@pytest.fixture
def stop_before_first_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make scrimmage test stop with a known error once it has accepted the file."""

    def stop(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the file was accepted")

    monkeypatch.setattr(runner.Runner, "__init__", stop)


@pytest.mark.usefixtures("stop_before_first_run")
def test_check_and_test_accept_the_same_files(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, text in GOOD.items():
        project.toml.write_text(text)

        assert cli.main(["check", str(project.toml)]) == OK, name
        output = capsys.readouterr()
        assert output.err == "", name
        assert output.out.startswith(f"{project.toml} is valid\n"), name

        assert cli.main(["test", str(project.toml)]) == INFRA, name
        assert "the file was accepted" in capsys.readouterr().err, name


@pytest.mark.usefixtures("stop_before_first_run")
def test_check_and_test_reject_the_same_files_with_the_same_message(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, text in BAD.items():
        project.toml.write_text(text)

        assert cli.main(["check", str(project.toml)]) == MISTAKE, name
        check = capsys.readouterr()
        messages = check.err.splitlines()
        assert all(message.startswith("scrimmage: [") for message in messages), name
        problems = plural(len(messages), "problem")
        assert check.out == f"scrimmage check: {problems}; nothing was run\n", name

        assert cli.main(["test", str(project.toml)]) == MISTAKE, name
        test = capsys.readouterr()
        assert test.err == check.err + "scrimmage: the test stopped before the first run\n", name


def test_check_starts_no_process_server_or_records_folder(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("scrimmage check started something")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(control.ControlServer, "__init__", refuse)

    assert cli.main(["check", str(project.toml)]) == OK
    assert cli.main(["check", "--json", str(project.toml)]) == OK
    project.edit('function = "acme.agent:answer"', 'command = "python3 bot.py {question}"')
    assert cli.main(["check", str(project.toml)]) == OK
    assert not (project.root / "scrimmage-runs").exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"[agent\nfunction = 1\n", "Expected ']'"),
        (b'[agent]\nfunction = "\xff"\n', "the file is not UTF-8 text"),
    ],
    ids=["not_toml", "not_utf8"],
)
def test_a_file_that_cannot_be_parsed_is_one_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, message: str
) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_bytes(content)
    assert cli.main(["check", str(path)]) == MISTAKE
    output = capsys.readouterr()
    assert output.err.startswith(f"scrimmage: scrimmage.toml: {message}")
    assert output.err.count("\n") == 1
    assert output.out == ONE_PROBLEM


@pytest.mark.parametrize("command", ["check", "test"])
def test_a_missing_file_says_to_run_init_and_links_the_docs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    assert cli.main([command, str(tmp_path / "scrimmage.toml")]) == MISTAKE
    first_line = capsys.readouterr().err.splitlines()[0]
    assert first_line == (
        "scrimmage: scrimmage.toml: cannot read it (No such file or directory). "
        "Run 'scrimmage init' to draft one, "
        "or see https://manishkumar97.github.io/scrimmage/quickstart/"
    )


def test_a_valid_file_prints_a_summary_and_a_note_about_writes(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    price_dates = {name: section.as_of for name, section in prices.shipped().sections}
    assert cli.main(["check", str(project.toml)]) == OK
    output = capsys.readouterr()
    assert output.err == ""
    assert output.out == (
        f"{project.toml} is valid\n"
        "\n"
        "  tests    1 test, 2 rows, 6 runs\n"
        "  tools    4\n"
        "  budget   $5\n"
        f"  prices   OpenAI {price_dates['openai']}, Anthropic {price_dates['anthropic']}\n"
        "\n"
        "note: writes is not set. List the tools that change data, or use [] if there are none.\n"
    )


def test_the_summary_says_when_there_is_no_tools_list_and_no_budget(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    project.edit("[agent]\n", '[agent]\nmax_cost_usd = "none"\nruns = 1\n')
    project.edit(
        'tools    = ["acme.tools:get_order", "acme.tools:check_inventory", '
        '"acme.tools:refund_order", "acme.tools:get_stock"]\n',
        "",
    )
    assert cli.main(["check", str(project.toml)]) == OK
    output = capsys.readouterr().out
    assert "  tests    1 test, 2 rows, 2 runs\n  tools    none\n  budget   none\n" in output


def test_check_reads_scrimmage_toml_in_the_current_folder_by_default(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(project.root)
    assert cli.main(["check"]) == OK
    assert capsys.readouterr().out.startswith("scrimmage.toml is valid\n")


def test_a_failure_of_scrimmage_itself_exits_3(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(path: Path) -> config.Config:
        raise RuntimeError("the reader broke")

    monkeypatch.setattr(config, "load", fail)
    assert cli.main(["check", str(project.toml)]) == INFRA
    output = capsys.readouterr()
    error = "RuntimeError('the reader broke')"
    assert f"scrimmage: infrastructure error in scrimmage check: {error}" in output.err
    assert output.out == "scrimmage check: the file was not checked; nothing was run\n"
