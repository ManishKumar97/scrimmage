"""Each command has a reference page, and the page lists every option the command takes.

The commands and their options are read from the parsers' own --help, so a new command or
option with no page or no row fails here. The page's title and its usage block must match --help.

What it does not check: the Default column of the Options table, the exit-code tables of cert,
path, schema, run and mcp (test_docs.py reads those of test, check, record, init, show and
prices update), a short option that has no long form, and that an example's output is what the
command prints.
"""

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from scrimmage import cli, mcp_server, run_command

PAGES = Path(__file__).parents[1] / "docs" / "reference" / "cli"
CHOICES = re.compile(r"(?m)^  \{([\w,-]+)\}$")
OPTION = re.compile(r"(?m)^  (?:-\w, )?(--[\w-]+)")
POSITIONAL = re.compile(r"(?m)^  (\w+)\s")


def help_of(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        cli.main([*argv, "--help"])
    assert stop.value.code == 0
    return capsys.readouterr().out


def commands(capsys: pytest.CaptureFixture[str]) -> list[list[str]]:
    """Every command the parser registers, as the words that name it."""
    found: list[list[str]] = []
    for name in CHOICES.findall(help_of([], capsys))[0].split(","):
        sub = CHOICES.findall(help_of([name], capsys))
        found += [[name, action] for action in sub[0].split(",")] if sub else [[name]]
    return found


def section(text: str, heading: str) -> str:
    """The text of one `## heading` of a page, up to the next one."""
    return text.split(f"\n## {heading}\n")[1].split("\n## ")[0]


def first_cells(table: str) -> str:
    """The first cell of every row of a table, which names the option or the argument."""
    return "\n".join(line.split("|")[1] for line in table.splitlines() if line.startswith("| `"))


def named(word: str, cells: str) -> bool:
    """Whether a cell starts with `word`, alone or followed by its value, such as `--runs N`."""
    return re.search(rf"`{re.escape(word)}[` ]", cells) is not None


def check_page(
    file: str,
    title: str,
    help_text: str,
    *,
    positional: Callable[[str], list[str]] = lambda text: [],
) -> None:
    page = (PAGES / f"{file}.md").read_text()
    assert page.startswith(f"# {title}\n"), f"{file}: the title is not {title}"
    usage = re.sub(r"\s+", " ", help_text.split("\n\n")[0])
    assert usage in re.sub(r"\s+", " ", section(page, "Usage")), f"{file}: not the --help usage"
    options = first_cells(section(page, "Options"))
    for flag in OPTION.findall(help_text):
        assert named(flag, options), f"{file}: no row for {flag}"
    arguments = first_cells(section(page, "Arguments"))
    for word in positional(help_text):
        assert named(word, arguments), f"{file}: no row for the argument {word}"


def positionals(help_text: str) -> list[str]:
    part = help_text.split("positional arguments:\n")
    return POSITIONAL.findall(part[1].split("\n\n")[0]) if len(part) > 1 else []


def test_every_command_has_a_page_with_a_row_for_every_option(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    found = commands(capsys)
    assert ["prices", "update"] in found and len(found) >= 9
    for words in found:
        check_page(
            "scrimmage-" + "-".join(words),
            "scrimmage " + " ".join(words),
            help_of(words, capsys),
            positional=positionals,
        )
    index = (PAGES / "index.md").read_text()
    top = help_of([], capsys)
    for flag in OPTION.findall(top):
        assert named(flag, first_cells(section(index, "Global options"))), flag
    for words in found:
        assert f"scrimmage-{'-'.join(words)}.md" in index, words


def test_the_mcp_server_page_has_a_row_for_every_option(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        mcp_server.settings_from(["--help"])
    assert stop.value.code == 0
    help_text = capsys.readouterr().out
    assert len(OPTION.findall(help_text)) == 7
    check_page("scrimmage-mcp", "scrimmage-mcp", help_text)


def test_the_run_command_page_names_its_usage_and_its_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_command.main(["--help"]) == 0
    help_text = capsys.readouterr().out
    page = (PAGES / "scrimmage-run.md").read_text()
    assert help_text.strip() in section(page, "Usage")
    options = first_cells(section(page, "Options"))
    assert named("--help", options) and named("--", options)
    assert named("command", first_cells(section(page, "Arguments")))
