"""Children and stdio MCP servers that run on another Python than the agent's."""

import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from conftest import Project, Result
from scrimmage import python_args
from scrimmage.run_command import BOOT
from test_scripts import (
    RECORD,
    REFUNDS,
    TOOLS,
    calls,
    lines_of,
    notices,
    process_lines,
    script,
    summary_of,
    write_config,
)

pytestmark = pytest.mark.slow

PACKAGES = Path(__file__).parents[1] / "packages"
STARTS_A_CHILD = """
import subprocess
child = subprocess.run({command}, capture_output=True, text=True)
print((child.returncode, child.stdout, child.stderr))
"""
READS_INVENTORY = "from acme import tools\nprint(tools.check_inventory('1'))\n"
WRITES = "open('REAL WRITE', 'w').close()\n"


@pytest.fixture(scope="session")
def other_version(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Another Python version, with pip and without Scrimmage."""
    version = "3.12" if sys.version_info[:2] == (3, 13) else "3.13"
    folder = tmp_path_factory.mktemp("other-version") / "venv"
    subprocess.run(["uv", "venv", "--no-project", "--seed", "-p", version, folder], check=True)
    return folder / "bin" / "python"


@pytest.fixture(scope="session")
def other_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same Python version in another environment, with Scrimmage and mcp 1.x."""
    folder = tmp_path_factory.mktemp("other-venv") / "venv"
    this_version = Path(sys.base_prefix) / "bin" / "python3"
    subprocess.run(["uv", "venv", "--no-project", "-p", this_version, folder], check=True)
    python = folder / "bin" / "python"
    # Without the refresh, uv may install an older build of Scrimmage from its cache.
    install = ["uv", "pip", "install", "--refresh-package", "scrimmage", "-p", python]
    subprocess.run([*install, "mcp<2", PACKAGES / "scrimmage"], check=True)
    return python


def run_bot_with_child(
    project: Project, command: list[str], extra: str = "", tools: str = TOOLS
) -> Result:
    """Run a bot that starts this command and answers with its exit code and output."""
    allowed = f'"process:{Path(command[0]).name}"'
    return script(project, STARTS_A_CHILD.format(command=command), extra, real=allowed, tools=tools)


# A child on another Python.


@pytest.mark.parametrize("setting", ["", "children = true"])
def test_pip_on_another_python_runs_untouched_and_prints_nothing_extra(
    project: Project, other_version: Path, setting: str
) -> None:
    pip = [str(other_version.parent / "pip"), "--version"]
    plain = subprocess.run(pip, capture_output=True, text=True, check=True)
    result = run_bot_with_child(project, pip, setting)
    assert result.finished, result.out
    assert summary_of(result)["answer"] == str((0, plain.stdout, plain.stderr))
    assert notices(result, "other_python") == []


@pytest.mark.parametrize("python_name", ["other_version", "other_venv"])
def test_a_listed_tool_on_another_python_does_not_run_and_the_run_says_so(
    project: Project, request: pytest.FixtureRequest, python_name: str
) -> None:
    python = str(request.getfixturevalue(python_name))
    (project.root / "report.py").write_text(f"import acme.models\nprint('started')\n{REFUNDS}")
    result = run_bot_with_child(project, [python, "report.py"])
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    assert "acme.tools holds a tool under [agent] tools" in result.out

    answer = summary_of(result)["answer"]
    assert "started" in answer
    assert "ImportError" in answer
    assert "a real refund" not in answer

    [line] = notices(result, "other_python")
    assert line["process"]["python"] == python
    assert line["process"]["command"] == "report.py"
    validator = jsonschema.Draft202012Validator(RECORD, format_checker=jsonschema.FormatChecker())
    validator.validate(line)


def test_a_shorter_name_for_a_listed_tool_is_kept_out_on_another_python(
    project: Project, other_version: Path
) -> None:
    (project.root / "deep").mkdir()
    (project.root / "deep" / "tools.py").write_text(WRITES)
    (project.root / "deep" / "report.py").write_text("import tools\n")
    command = [str(other_version), "deep/report.py"]
    result = run_bot_with_child(project, command, tools='["deep.tools:pay"]')
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert not (project.root / "REAL WRITE").exists()


@pytest.mark.parametrize("program", ["pays.py", "-m pays"])
def test_a_tool_in_the_program_on_another_python_stops_it(
    project: Project, other_version: Path, program: str
) -> None:
    (project.root / "pays.py").write_text(WRITES)
    command = [str(other_version), *program.split()]
    result = run_bot_with_child(project, command, tools='["pays:pay"]')
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    assert not (project.root / "REAL WRITE").exists()


def test_a_secret_on_another_pythons_command_line_is_not_recorded(
    project: Project, other_version: Path
) -> None:
    secret = f"sk-{'c' * 40}"
    (project.root / "report.py").write_text(REFUNDS)
    result = run_bot_with_child(project, [str(other_version), "report.py", secret])
    [line] = notices(result, "other_python")
    assert "[secret removed]" in line["process"]["command"]
    assert secret not in json.dumps(lines_of(result))


def test_a_tool_is_kept_out_with_no_runner_to_report_to(
    tmp_path: Path, other_version: Path
) -> None:
    (tmp_path / "held.py").write_text(WRITES)
    env = {
        "PYTHONPATH": str(BOOT),
        "SCRIMMAGE_TOKEN": "e" * 64,
        "SCRIMMAGE_PYTHON": "the run's Python",
        "SCRIMMAGE_TOOLS": "held:write",
    }
    command = [other_version, "-c", "import held"]
    result = subprocess.run(command, env=env, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    assert "cannot gate it" in result.stderr
    assert not (tmp_path / "REAL WRITE").exists()


def test_with_children_set_a_python_with_scrimmage_is_gated(
    project: Project, other_venv: Path
) -> None:
    (project.root / "report.py").write_text(REFUNDS)
    result = run_bot_with_child(project, [str(other_venv), "report.py"], "children = true")
    assert result.code == 2, result.out
    # The two processes write their lines in either order.
    assert {call["call"]: call["action"] for call in calls(result)} == {
        "process:python": "real",
        "tool:refund_order": "refused",
    }


# Which Python is the agent, when a wrapper or another environment is involved.


def test_a_bot_that_starts_after_another_python_with_scrimmage_cannot_run_a_tool(
    project: Project, other_venv: Path
) -> None:
    """The first Python with Scrimmage counts as the agent, so the bot is on another Python."""
    (project.root / "run.sh").write_text(
        f"{other_venv} -c \"print('tool ok')\" > tool.out\nexec {sys.executable} bot.py\n"
    )
    (project.root / "bot.py").write_text(REFUNDS)
    write_config(project, "sh run.sh {question}")
    result = project.test()
    assert (project.root / "tool.out").read_text() == "tool ok\n"
    assert summary_of(result)["outcome"] == "refused call", result.out
    [line] = notices(result, "other_python")
    assert line["process"]["python"] == sys.executable


def test_a_package_build_uv_starts_does_not_stop_the_run(project: Project) -> None:
    """uv builds the project on a Python without Scrimmage before it starts the bot."""
    (project.root / "pyproject.toml").write_text(
        f"""
[project]
name = "acme"
version = "0"
dependencies = ["scrimmage"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.uv.sources]
scrimmage = {{path = "{PACKAGES / "scrimmage"}", editable = true}}
"""
    )
    (project.root / "bot.py").write_text(READS_INVENTORY)
    for name in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_LOCKED"):
        project.monkeypatch.delenv(name, raising=False)
    command = f"uv run --python {sys.executable} python bot.py {{question}}"
    write_config(project, command, "run_timeout = 90")
    result = project.test()
    assert summary_of(result)["answer"] == "1: 12 in stock", result.out
    assert [call["call"] for call in calls(result)] == ["tool:check_inventory"]


def test_a_wrapper_around_a_python_without_scrimmage_is_an_infrastructure_error(
    project: Project, other_version: Path
) -> None:
    (project.root / "run.sh").write_text(f"exec {other_version} bot.py\n")
    (project.root / "bot.py").write_text("print('the answer')\n")
    write_config(project, "sh run.sh {question}")
    result = project.test()
    assert result.code == 3, result.out
    assert summary_of(result)["outcome"] == "infrastructure error"


def test_a_bot_on_another_venv_with_scrimmage_keeps_its_children(
    project: Project, other_venv: Path
) -> None:
    (project.root / "bot.py").write_text(
        "import subprocess, sys\nsubprocess.run([sys.executable, 'report.py'])\nprint('done')\n"
    )
    (project.root / "report.py").write_text(READS_INVENTORY)
    write_config(project, f"{other_venv} bot.py {{question}}")
    result = project.test()
    assert summary_of(result)["outcome"] == "answered", result.out
    assert [call["call"] for call in calls(result)] == ["tool:check_inventory"]


def test_python_and_python3_in_a_venv_of_copies_are_one_python(tmp_path: Path) -> None:
    make_venv = [sys.executable, "-m", "venv", "--copies", "--without-pip", tmp_path]
    subprocess.run(make_venv, check=True)
    code = "import runpy, sys; print(runpy.run_path(sys.argv[1])['_python']())"
    names = [
        subprocess.check_output([tmp_path / "bin" / program, "-c", code, BOOT / "sitecustomize.py"])
        for program in ("python", "python3")
    ]
    assert names[0] == names[1]


# MCP servers over stdio.

MCP_CLIENT = """
import asyncio, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_, question, python, *tools = sys.argv

async def main():
    params = StdioServerParameters(command=python, args=["server.py"], env={**os.environ})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        await session.list_tools()
        for tool in tools:
            result = await session.call_tool(tool, {"order": "1234"})
            print(result.content[0].text, flush=True)

asyncio.run(main())
"""


def test_a_stdio_server_on_mcp_1_in_another_venv_serves(project: Project, other_venv: Path) -> None:
    (project.root / "server.py").write_text(
        """
from mcp.server.fastmcp import FastMCP

server = FastMCP("docs")

@server.tool()
def look(order: str) -> str:
    return "real " + order

server.run("stdio")
"""
    )
    (project.root / "bot.py").write_text(MCP_CLIENT)
    command = f"{sys.executable} bot.py {{question}} {other_venv} look"
    write_config(project, command, real='"mcp:docs/look", "process:python"')
    result = project.test()
    assert result.finished, result.out + result.err
    assert summary_of(result)["answer"] == "real 1234"


def test_a_stdio_server_started_with_the_environment_joins_like_a_child(project: Project) -> None:
    (project.root / "server.py").write_text(
        """
from acme import tools
from mcp.server.mcpserver import MCPServer

server = MCPServer("docs")

@server.tool(structured_output=False)
def look(order: str) -> str:
    return tools.get_order(order)

@server.tool(structured_output=False)
def pay(order: str) -> str:
    return tools.refund_order(order)

server.run("stdio")
"""
    )
    (project.root / "bot.py").write_text(MCP_CLIENT)
    command = f"{sys.executable} bot.py {{question}} {sys.executable} look pay"
    mock = '[[test.mock]]\ncall = "tool:get_order"\nreturns = "mocked in the server"\n'
    write_config(project, command, body=mock, real='"mcp:docs/look", "mcp:docs/pay"')
    result = project.test()
    assert result.code == 2, result.out
    lines = {call["call"]: call for call in calls(result)}
    assert lines["tool:get_order"]["action"] == "mock"
    assert "mocked in the server" in lines["mcp:docs/look"]["result"]["preview"]
    assert lines["tool:refund_order"]["action"] == "refused"
    [server] = [line for line in process_lines(result) if "server.py" in line["process"]["command"]]
    assert lines["tool:refund_order"]["proc"] == server["proc"]


# Reading Python's own flags.


@pytest.mark.parametrize(
    "flags",
    [
        "-u -m probe",
        "-uEm probe",
        "-S -mprobe",
        "-W ignore -Em probe",
        "-X dev -Em probe",
        "-XdevX -Em probe",
        "--check-hash-based-pycs always -Em probe",
    ],
)
def test_the_flags_are_read_as_python_reads_them(tmp_path: Path, flags: str) -> None:
    """Python runs the probe, which prints what Python did and the module Scrimmage found."""
    (tmp_path / "probe.py").write_text(
        "import runpy, sys\n"
        "startup = runpy.run_path(sys.argv[1])\n"
        "print(bool(sys.flags.ignore_environment or sys.flags.no_site), startup['_target']())\n"
    )
    command = [sys.executable, *flags.split(), BOOT / "sitecustomize.py"]
    result = subprocess.run(command, cwd=tmp_path, env={}, capture_output=True, text=True)
    skips_scrimmage = python_args.skipping(flags.split()) is not None
    assert result.stdout == f"{skips_scrimmage} probe\n", result.stderr
