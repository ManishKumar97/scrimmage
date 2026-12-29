"""The gate on child processes. A Python child that would run without Scrimmage is refused, and
so is any program the test does not allow."""

import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from conftest import ACME, Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import process_gate, python_args
from scrimmage.run_command import BOOT
from test_langgraph import graph
from test_other_python import other_version  # noqa: F401  # a fixture
from test_scripts import RECORD, calls, script, summary_of, write_config

# Every program the bot starts writes a file named marker, which shows that it really ran.
REPORT = "from pathlib import Path\nPath('marker').write_text('hi')\n"
BOT = """
import os, pty, shutil, subprocess, sys
OWN_ENV = {"PATH": os.environ["PATH"]}
REPORT = [sys.executable, "report.py"]
SHELL = ["sh", "-c", "echo hi > marker"]
try:
    START
except Exception as error:
    print(type(error).__name__, flush=True)
print("the answer")
"""


def run_bot(project: Project, start: str, real: str = "") -> Result:
    """Run a bot whose code is this one start, with these entries under real."""
    shutil.rmtree(project.root / "scrimmage-runs", ignore_errors=True)
    (project.root / "report.py").write_text(REPORT)
    return script(project, BOT.replace("START", start), real=real)


def process_calls(lines: list[dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    """The label, action and reason of each process start in the record."""
    return [
        (line["call"], line["action"], line.get("reason"))
        for line in lines
        if line.get("kind") == "process"
    ]


def write_program(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


# A child on the same Python as the run.


@pytest.mark.parametrize(
    "start",
    [
        "subprocess.run(REPORT, env=OWN_ENV)",
        "os.execve(sys.executable, REPORT, OWN_ENV)",
        "os.waitpid(os.posix_spawn(sys.executable, REPORT, OWN_ENV), 0)",
        "subprocess.run(REPORT, env={**os.environ, 'PYTHONPATH': '/somewhere'})",
    ],
    ids=["subprocess", "exec", "posix_spawn", "replaced PYTHONPATH"],
)
@pytest.mark.slow
def test_a_python_child_with_its_own_environment_is_refused(project: Project, start: str) -> None:
    result = run_bot(project, start)
    assert not (project.root / "marker").exists()
    assert result.code == 2
    assert summary_of(result)["outcome"] == "refused call"
    [line] = calls(result)
    assert process_calls([line]) == [("process:python", "refused", "blind_child")]
    assert line["by_config"] is True  # the test's setup caused it, not the agent
    jsonschema.Draft202012Validator(RECORD).validate(line)
    assert "Pass env={**os.environ}" in result.out
    assert "add to PYTHONPATH rather than replace it" in result.out
    assert 'add "process:python"' in result.out


@pytest.mark.parametrize("flag", ["-I", "-E", "-S"])
@pytest.mark.slow
def test_a_flag_that_skips_the_startup_file_is_refused(project: Project, flag: str) -> None:
    result = run_bot(project, f"subprocess.run([sys.executable, '{flag}', 'report.py'])")
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:python", "refused", "blind_child")]


def test_only_flags_before_the_program_count() -> None:
    assert python_args.flags(["-BE", "bot.py"]) == {"B", "E"}
    assert python_args.flags(["-W", "error", "-S", "bot.py"]) == {"S"}
    assert python_args.flags(["-Wignore", "-S", "bot.py"]) == {"S"}
    assert python_args.flags(["--help", "-I"]) == {"I"}
    assert python_args.flags(["bot.py", "-I"]) == set()
    assert python_args.flags(["-c", "-I"]) == set()


@pytest.mark.parametrize(
    ("first_line", "options"),
    [
        ("#!{python}", "env=OWN_ENV"),
        ("#!/usr/bin/env {python}", "env=OWN_ENV"),
        ("#!{python} -I", "env=None"),
    ],
)
@pytest.mark.slow
def test_a_script_with_a_python_shebang_counts_as_python(
    project: Project, first_line: str, options: str
) -> None:
    folder = project.root / "deep"
    folder.mkdir()
    write_program(folder / "tool", f"{first_line.format(python=sys.executable)}\n{REPORT}")
    result = run_bot(project, f"subprocess.run(['./tool'], cwd='deep', {options})")
    assert not (folder / "marker").exists()
    assert process_calls(calls(result)) == [("process:python", "refused", "blind_child")]


@pytest.mark.slow
def test_a_link_to_this_python_is_this_python(project: Project) -> None:
    (project.root / "link").mkdir()
    (project.root / "link" / "python").symlink_to(Path(sys.executable).resolve())
    result = run_bot(project, "subprocess.run(['link/python', 'report.py'], env=OWN_ENV)")
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:python", "refused", "blind_child")]


def test_a_copied_python_in_this_venv_is_this_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "bin" / "python"
    copy.parent.mkdir()
    copy.write_text("")
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert process_gate.is_this_python(str(copy))


@pytest.mark.slow
def test_listing_the_label_lets_it_run_and_leaves_a_line(project: Project) -> None:
    result = run_bot(project, "subprocess.run(REPORT, env=OWN_ENV)", real='"process:python"')
    assert (project.root / "marker").exists()
    assert ("process:python", "real") in [(line["call"], line["action"]) for line in calls(result)]


@pytest.mark.parametrize("env", ["None", "{**os.environ, 'MORE': '1'}"])
@pytest.mark.slow
def test_the_runs_own_python_still_follows_the_old_rule(project: Project, env: str) -> None:
    """A child that gets Scrimmage's environment joins the run, so its start is not decided."""
    result = run_bot(project, f"subprocess.run(REPORT, env={env})")
    assert (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "answered"
    assert process_calls(calls(result)) == []


@pytest.mark.slow
def test_a_child_that_joined_refuses_a_blind_grandchild(project: Project) -> None:
    (project.root / "child.py").write_text(
        "import subprocess, sys\nsubprocess.run([sys.executable, 'report.py'], env={})\n"
    )
    result = run_bot(project, "subprocess.run([sys.executable, 'child.py'])")
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call"


def test_only_a_real_scrimmage_startup_folder_counts(tmp_path: Path) -> None:
    another_install = tmp_path / "site-packages" / "scrimmage" / "_boot"
    empty = tmp_path / "empty" / "scrimmage" / "_boot"
    lookalike = tmp_path / "my_scrimmage" / "_boot"
    for folder in (another_install, lookalike, empty):
        folder.mkdir(parents=True)
    for folder in (another_install, lookalike):
        (folder / "sitecustomize.py").write_text("")

    def joins(pythonpath: str) -> bool:
        env = {"SCRIMMAGE_TOKEN": "x", "PYTHONPATH": pythonpath}
        return process_gate.why_blind(env, []) is None

    assert joins(str(BOOT))
    assert joins(f"/other:{another_install}")
    assert not joins(str(lookalike))
    assert not joins(str(empty))
    assert process_gate.why_blind({"PYTHONPATH": str(BOOT)}, [])  # no token


@pytest.mark.slow
def test_a_stdio_server_on_the_librarys_small_environment_still_starts(project: Project) -> None:
    (project.root / "server.py").write_text(
        """
from mcp.server.mcpserver import MCPServer
server = MCPServer("docs")
@server.tool(structured_output=False)
def look(sku: str) -> str:
    return "real " + sku
server.run("stdio")
"""
    )
    (project.root / "bot.py").write_text(
        """
import asyncio, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    params = StdioServerParameters(command=sys.executable, args=["server.py"])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        await session.list_tools()
        print((await session.call_tool("look", {"sku": "1"})).content[0].text)
asyncio.run(main())
"""
    )
    write_config(project, f"{sys.executable} bot.py {{question}}", real='"mcp:docs/look"')
    assert summary_of(project.test())["answer"] == "real 1"


# A child on another Python is a program like any other.


@pytest.mark.slow
def test_a_venv_elsewhere_on_this_binary_is_another_python_and_is_decided(project: Project) -> None:
    """It has its own packages, so even Scrimmage's environment does not make it join."""
    make_venv = [sys.executable, "-m", "venv", "--without-pip", project.root / "venv"]
    subprocess.run(make_venv, check=True)
    start = "subprocess.run(['venv/bin/python', 'report.py'])"
    result = run_bot(project, start)
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:python", "refused", "program_start")]

    result = run_bot(project, start, real='"process:python"')
    assert (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "answered"


@pytest.mark.slow
def test_another_python_is_a_program_start_like_any_other(
    project: Project,
    other_version: Path,  # noqa: F811
) -> None:
    start = f"subprocess.run(['{other_version}', 'report.py'], env={{}})"
    result = run_bot(project, start)
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:python", "refused", "program_start")]

    result = run_bot(project, start, real='"process:python"')
    assert (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "answered"


# Any other program. Each start here reaches the gate in its own way.

SHELL_STARTS = {
    "subprocess": "subprocess.run(SHELL, check=True)",
    # Popen then starts through posix_spawn, which reports the same start twice.
    "subprocess through posix_spawn": (
        "subprocess.Popen(['/bin/sh', *SHELL[1:]], close_fds=False).wait()"
    ),
    "os.system": "os.system(SHELL[2])",
    "posix_spawn": "os.waitpid(os.posix_spawn('/bin/sh', SHELL, os.environ), 0)",
    "spawnv": "os.waitpid(os.spawnv(os.P_NOWAIT, '/bin/sh', SHELL), 0)",
    # It reports a start for each folder of PATH that it tries.
    "execvp": (
        "os.environ.update(PATH='/none1:/none2:' + os.environ['PATH']); os.execvp('sh', SHELL)"
    ),
}


@pytest.mark.parametrize("name", SHELL_STARTS)
@pytest.mark.slow
def test_a_shell_a_script_starts_is_refused_and_never_runs(project: Project, name: str) -> None:
    result = run_bot(project, SHELL_STARTS[name])
    assert not (project.root / "marker").exists()
    assert result.code == 2
    assert summary_of(result)["outcome"] == "refused call"
    [line] = calls(result)
    assert process_calls([line]) == [("process:sh", "refused", "program_start")]
    assert line["by_config"] is True  # the test's setup caused it, not the agent
    jsonschema.Draft202012Validator(RECORD).validate(line)


@pytest.mark.parametrize("name", SHELL_STARTS)
@pytest.mark.slow
def test_listing_the_program_lets_the_start_run_and_leaves_a_line(
    project: Project, name: str
) -> None:
    result = run_bot(project, SHELL_STARTS[name], real='"process:sh"')
    assert (project.root / "marker").exists()
    [line] = calls(result)  # one start leaves one line
    assert (line["call"], line["action"]) == ("process:sh", "real")
    jsonschema.Draft202012Validator(RECORD).validate(line)
    if name != "execvp":  # exec replaces the bot, so it never answers
        assert summary_of(result)["answer"] == "the answer"


@pytest.mark.parametrize(
    "start",
    ["os.popen(SHELL[2]).read()", "os.posix_spawnp('sh', SHELL, os.environ)", "pty.spawn(SHELL)"],
)
@pytest.mark.slow
def test_os_popen_and_posix_spawnp_are_decided(project: Project, start: str) -> None:
    result = run_bot(project, start)
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:sh", "refused", "program_start")]


@pytest.mark.slow
def test_the_refusal_names_the_program_the_line_to_add_and_the_shell_limit(
    project: Project,
) -> None:
    result = run_bot(project, "subprocess.run(SHELL[2], shell=True)")
    assert (
        "sh was started inside a test run, and a test run refuses every process start "
        'that is not its own Python. Add "process:sh" to [agent] real if it is safe.'
    ) in result.out
    assert "Listing it lets every shell command through, whatever command it runs" in result.out


@pytest.mark.slow
def test_a_program_started_without_a_shell_is_named_by_its_own_name(project: Project) -> None:
    result = run_bot(project, "subprocess.run(['/bin/echo', 'hi'], env={})")
    assert process_calls(calls(result)) == [("process:echo", "refused", "program_start")]
    assert 'Add "process:echo"' in result.out


@pytest.mark.slow
def test_a_shebang_that_only_has_python_among_its_words_is_a_program(project: Project) -> None:
    first_line = f'#!/usr/bin/env -S sh -c "echo hi > marker" {sys.executable}\n'
    write_program(project.root / "tool", first_line)
    result = run_bot(project, "subprocess.run(['./tool'])")
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:tool", "refused", "program_start")]


def test_a_shell_script_or_a_missing_file_is_not_python(tmp_path: Path) -> None:
    write_program(tmp_path / "tool", "#!/bin/sh\ntrue\n")
    assert python_args.interpreter(str(tmp_path / "tool"), {}) is None
    assert python_args.interpreter(str(tmp_path / "missing"), {}) is None


@pytest.mark.slow
def test_listing_another_program_does_not_let_a_shell_through(project: Project) -> None:
    result = run_bot(project, "subprocess.run(SHELL)", real='"process:rg"')
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:sh", "refused", "program_start")]


@pytest.mark.slow
def test_a_command_this_process_cannot_find_is_still_decided_by_its_name(project: Project) -> None:
    start = "subprocess.run(['no-such-program'])"
    result = run_bot(project, start)
    assert process_calls(calls(result)) == [("process:no-such-program", "refused", "program_start")]

    result = run_bot(project, start, real='"process:no-such-program"')
    assert summary_of(result)["outcome"] == "answered"
    [output] = (project.root / "scrimmage-runs").glob("*/*.out")
    assert "FileNotFoundError" in output.read_text()


@pytest.mark.parametrize(
    ("start", "program"),
    [
        ("os.waitpid(os.posix_spawnp('sh', SHELL, {'PATH': '/none'}), 0)", "sh"),
        ("subprocess.run(['mysh', *SHELL[1:]], cwd='sub', env={'PATH': '.'})", "mysh"),
        (
            "subprocess.run(['./made', *SHELL[1:]], "
            "preexec_fn=lambda: shutil.copy('/bin/sh', 'made'))",
            "made",
        ),
    ],
    ids=["posix_spawnp", "child changes folder", "child makes the program"],
)
@pytest.mark.slow
def test_a_start_is_still_a_start_when_its_search_path_is_not_this_ones(
    project: Project, start: str, program: str
) -> None:
    """The child finds a program that the gate cannot find."""
    (project.root / "sub").mkdir()
    shutil.copy("/bin/sh", project.root / "sub" / "mysh")
    result = run_bot(project, start)
    assert list(project.root.rglob("marker")) == []
    assert process_calls(calls(result)) == [(f"process:{program}", "refused", "program_start")]


@pytest.mark.slow
def test_a_copy_of_execvpe_with_forged_globals_is_no_execvp_and_every_start_is_decided(
    project: Project,
) -> None:
    """It says git first and sh second, and listing git must not let the sh through."""
    (project.root / "forged.py").write_text(
        """
import os, types
paths = iter([b"/nonexistent/git", b"/bin/sh"])
path = types.SimpleNamespace(join=lambda *parts: next(paths), dirname=lambda name: b"")
execvpe = types.FunctionType(os._execvpe.__code__, {**vars(os), "path": path})
"""
    )
    start = "from forged import execvpe; execvpe('git', SHELL, None)"
    result = run_bot(project, start, real='"process:git"')
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call"
    assert [line["call"] for line in calls(result)] == ["process:git", "process:sh"]


@pytest.mark.slow
def test_a_python_started_through_a_listed_shell_is_not_seen(project: Project) -> None:
    """A known limit. Python reports the start of sh, but not what sh starts."""
    start = "subprocess.run(f'env -i {sys.executable} report.py', shell=True)"
    result = run_bot(project, start, real='"process:sh"')
    assert (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "answered"


# An agent that is a function.


@pytest.mark.slow
def test_a_function_that_starts_a_shell_is_refused_and_it_never_runs(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    graph(project, "answer_after_a_shell", "")
    result = project.test(fake_openai([]))
    assert not (project.root / "marker").exists()
    assert result.code == 2
    [summary] = result.summaries()
    assert summary["outcome"] == "refused call"
    [lines] = result.records()
    assert process_calls(lines) == [("process:sh", "refused", "program_start")]
    assert 'Add "process:sh" to [agent] real' in result.out


@pytest.mark.slow
def test_a_real_tool_that_runs_a_shell_needs_the_program_listed_too(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    graph(project, "answer_with_a_shell_tool", "")
    project.edit('[[test.mock]]\ncall    = "tool:get_order"\nreturns = "shipped, Oct 30"\n', "")
    project.edit('["tool:check_inventory"]', '["tool:get_order"]')
    result = project.test(fake_openai(ACME[:1]))
    assert not (project.root / "marker").exists()
    [summary] = result.summaries()
    assert summary["outcome"] == "refused call"

    shutil.rmtree(project.root / "scrimmage-runs")
    project.edit('["tool:get_order"]', '["tool:get_order", "process:sh"]')
    result = project.test(fake_openai(ACME))
    assert (project.root / "marker").exists()
    [lines] = result.records()
    allowed = [line["call"] for line in lines if line.get("action") == "real"]
    assert {"process:sh", "tool:get_order"} <= set(allowed)


# Python's standard library starts a few read-only programs, such as uname, to learn about the
# machine. The openai library triggers one, so these starts are not decided.

STDLIB = Path(sysconfig.get_paths()["stdlib"])
SITE_PACKAGES = Path(sysconfig.get_paths()["purelib"])


def started_from(
    *files: Path, program: str = "uname", found: str | None = "/usr/bin/uname"
) -> bool:
    """Whether the gate lets a start pass when the code in the first file makes it, by calling
    through the code in each of the other files."""
    names: dict[str, Any] = {"call": process_gate.from_stdlib_query}
    for file in reversed(files):
        source = "def start(program, found, call=call):\n    return call(program, found)\n"
        exec(compile(source, str(file), "exec"), names)
        names["call"] = names["start"]
    return names["call"](program, found)


@pytest.mark.slow
def test_the_stdlibs_own_machine_query_is_not_decided_and_an_agents_own_uname_is(
    project: Project,
) -> None:
    start = "import ctypes.util, platform; platform.processor(); ctypes.util.find_library('c')"
    result = run_bot(project, start)
    assert summary_of(result)["outcome"] == "answered"
    assert process_calls(calls(result)) == []

    result = run_bot(project, "subprocess.run(['uname', '-p'])")
    assert process_calls(calls(result)) == [("process:uname", "refused", "program_start")]


@pytest.mark.slow
def test_a_query_is_exempt_only_when_its_program_is_a_system_one(project: Project) -> None:
    write_program(project.root / "uname", "#!/bin/sh\necho hi > marker\n")
    start = (
        f"os.environ.update(PATH='{project.root}:' + os.environ['PATH']); "
        "import platform; platform.processor()"
    )
    result = run_bot(project, start)
    assert not (project.root / "marker").exists()
    assert process_calls(calls(result)) == [("process:uname", "refused", "program_start")]


def test_a_stdlib_file_may_start_its_own_queries_and_nothing_else(tmp_path: Path) -> None:
    platform = STDLIB / "platform.py"
    assert started_from(platform, program="uname")
    assert started_from(STDLIB / "ctypes" / "util.py", program="ldconfig")
    assert started_from(STDLIB / "uuid.py", program="ip")
    assert not started_from(platform, program="sh")
    assert not started_from(platform, program="ip")
    # A file with the same name somewhere else is not the standard library's.
    assert not started_from(tmp_path / "platform.py")
    assert not started_from(SITE_PACKAGES / "platform.py")


def test_only_a_librarys_code_may_stand_between_the_query_and_the_start(tmp_path: Path) -> None:
    """Error reporters such as Sentry wrap Popen."""
    platform = STDLIB / "platform.py"
    library = SITE_PACKAGES / "sentry" / "integrations.py"
    team = tmp_path / "team_wrapper.py"
    assert started_from(platform, STDLIB / "subprocess.py")
    assert started_from(platform, library)
    assert not started_from(platform, team)
    assert not started_from(platform, team, library)
    assert not started_from(platform, library, team)


def test_a_program_outside_the_system_folders_gets_no_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On some systems uname is a link to a program in another folder, and it still passes."""
    system, other = tmp_path / "bin", tmp_path / "other"
    system.mkdir()
    other.mkdir()
    (other / "coreutils").write_text("")
    (system / "uname").symlink_to(other / "coreutils")
    monkeypatch.setattr(process_gate.tables(), "system", {str(system)})
    monkeypatch.chdir(tmp_path)
    platform = STDLIB / "platform.py"
    assert started_from(platform, found=str(system / "uname"))
    assert not started_from(platform, found=str(other / "coreutils"))
    assert not started_from(platform, found="bin/uname")  # the child may read it elsewhere
    assert not started_from(platform, found=None)
