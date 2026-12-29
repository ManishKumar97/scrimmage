"""Tests that the docs page of each command matches what its --help prints."""

import contextlib
import io
import re
from collections.abc import Callable

import pytest

from scrimmage import cli, mcp_server, run_command

COMMANDS = ["test", "check", "record", "init", "show", "prices update", "cert", "schema", "path"]
Program = Callable[[list[str]], object]


def read_help(program: Program, command: str = "") -> str:
    """Return what the program prints for --help."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
        program([*command.split(), "--help"])
    return output.getvalue()


def read_page(config: pytest.Config, name: str) -> str:
    return (config.rootpath / "docs" / "reference" / "cli" / f"{name}.md").read_text()


@pytest.mark.parametrize(
    ("page_name", "program", "command"),
    [
        ("index", cli.main, ""),
        ("scrimmage-run", run_command.main, ""),
        ("scrimmage-mcp", mcp_server.settings_from, ""),
        *((f"scrimmage-{name.replace(' ', '-')}", cli.main, name) for name in COMMANDS),
    ],
)
def test_a_page_shows_the_usage_and_every_option(
    pytestconfig: pytest.Config, page_name: str, program: Program, command: str
) -> None:
    help_text = read_help(program, command)
    page = read_page(pytestconfig, page_name)

    usage = help_text.split("\n\n")[0]
    assert " ".join(usage.split()) in " ".join(page.split())

    documented = [line.split("|")[1] for line in page.splitlines() if line.startswith("|")]
    for option in re.findall(r"^  (?:-\w, )?(--[\w-]+)", help_text, re.MULTILINE):
        assert any(f"`{option}" in cell for cell in documented), f"{option} has no table row"


def test_a_new_command_must_be_added_to_the_list_above() -> None:
    choices = re.findall(r"{(.+?)}", read_help(cli.main))[0]
    assert set(choices.split(",")) == {name.split()[0] for name in COMMANDS}
