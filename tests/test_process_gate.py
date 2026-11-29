"""A Python child that would run with no gates is refused where it starts."""

import shutil
import stat
import subprocess
import sys
import sysconfig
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

WRITE = "from pathlib import Path\nPath('REAL WRITE').write_text('done')\n"
STARTS = {
    "subprocess": "subprocess.run([sys.executable, 'report.py'], env=ENV)",
    "popen": "subprocess.Popen([sys.executable, 'report.py'], env=ENV).wait()",
    "exec": "os.execve(sys.executable, CHILD, ENV)",
    "spawnve": "os.waitpid(os.spawnve(os.P_NOWAIT, sys.executable, CHILD, ENV), 0)",
    "posix_spawn": "os.waitpid(os.posix_spawn(sys.executable, CHILD, ENV), 0)",
    "asyncio": "asyncio.run(run())",
}
PROGRAM = """
import asyncio, contextlib, os, subprocess, sys
ENV = {{"PATH": os.environ["PATH"]}}
CHILD = [sys.executable, "report.py"]
async def run():
    child = await asyncio.create_subprocess_exec(sys.executable, "report.py", env=ENV)
    await child.wait()
try:
    {start}
except Exception as exc:
    print(type(exc).__name__, exc, flush=True)
print("the answer")
"""


def again(project: Project, real: str) -> Result:
    """The same test with a new real line, in a record folder of its own."""
    shutil.rmtree(project.root / "scrimmage-runs")
    project.edit('real = ["tool:check_inventory"]', f"real = [{real}]")
    return project.test()


def blind_run(project: Project, start: str) -> Result:
    (project.root / "report.py").write_text(WRITE)
    return script(project, PROGRAM.format(start=start))


@pytest.mark.design("blind.refused")
@pytest.mark.parametrize("how", sorted(STARTS))
@pytest.mark.slow
def test_a_python_child_with_its_own_environment_is_refused(project: Project, how: str) -> None:
    result = blind_run(project, STARTS[how])
    assert not (project.root / "REAL WRITE").exists()
    assert result.code == 2 and summary_of(result)["outcome"] == "refused call", result.out
    line = calls(result)[0]
    assert (line["call"], line["kind"], line["reason"]) == (
        "process:python",
        "process",
        "blind_child",
    )
    assert "Pass env={**os.environ}" in result.out and 'add "process:python"' in result.out
    assert line["by_config"] is True  # the test's setup caused it, not the agent
    jsonschema.Draft202012Validator(RECORD).validate(line)


@pytest.mark.design("blind.flags")
@pytest.mark.parametrize(
    "flags", [["-I"], ["-E"], ["-S"], ["-B", "-I"], ["-BE"], ["-W", "error", "-S"]]
)
@pytest.mark.slow
def test_a_flag_that_skips_the_startup_file_is_refused(project: Project, flags: list[str]) -> None:
    start = f"subprocess.run([sys.executable, *{flags!r}, 'report.py'])"
    result = blind_run(project, start)
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.design("blind.shebang")
@pytest.mark.parametrize("line", ["{python}", "{python} -I", "/usr/bin/env {python}"])
@pytest.mark.slow
def test_a_script_with_a_python_shebang_counts_as_python(project: Project, line: str) -> None:
    tool = project.root / "tool"
    tool.write_text(f"#!{line.format(python=sys.executable)}\n{WRITE}")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    env = "" if "-I" in line else ", env={'PATH': os.environ['PATH']}"
    result = blind_run(project, f"subprocess.run(['./tool']{env})")
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.design("blind.listed")
@pytest.mark.slow
def test_listing_the_label_lets_it_run_and_leaves_a_line(project: Project) -> None:
    result = blind_run(project, STARTS["subprocess"])
    assert not (project.root / "REAL WRITE").exists()
    project.edit('real = ["tool:check_inventory"]', 'real = ["process:python"]')
    allowed = project.test()
    assert (project.root / "REAL WRITE").exists(), result.out
    assert any(
        x.get("call") == "process:python" and x.get("action") == "real"
        for lines in allowed.records()
        for x in lines
    ), allowed.out


@pytest.mark.design("blind.joined_passes")
@pytest.mark.slow
def test_a_child_given_the_environment_with_more_in_it_runs(project: Project) -> None:
    start = "subprocess.run([sys.executable, 'report.py'], env={**os.environ, 'MORE': '1'})"
    result = blind_run(project, start)
    assert (project.root / "REAL WRITE").exists()
    assert summary_of(result)["answer"] == "the answer", result.out


@pytest.mark.design("blind.not_python_decided")
@pytest.mark.parametrize(
    ("start", "program"),
    [
        ("print(subprocess.run(['/bin/echo', 'x'], env={}, capture_output=True).stdout)", "echo"),
        ("subprocess.run(['true'], env={'PATH': os.environ['PATH']})", "true"),
        ("subprocess.run('python-is-a-word', shell=True, env={'PATH': '/bin'}, stderr=-3)", "sh"),
        ("subprocess.run(['sh', '-c', 'true'], env={'PATH': os.environ['PATH']})", "sh"),
    ],
)
@pytest.mark.slow
def test_a_child_that_is_not_python_is_decided_whatever_its_environment(
    project: Project, start: str, program: str
) -> None:
    result = script(project, PROGRAM.format(start=start))
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in calls(result)] == [f"process:{program}"]
    allowed = again(project, f'"process:{program}"')
    assert summary_of(allowed)["outcome"] == "answered", allowed.out


@pytest.mark.design("blind.replaced_pythonpath")
@pytest.mark.slow
def test_a_replaced_pythonpath_is_blind_and_the_message_says_so(project: Project) -> None:
    start = "subprocess.run(CHILD, env={**os.environ, 'PYTHONPATH': '/somewhere'})"
    result = blind_run(project, start)
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert "add to PYTHONPATH rather than replace it" in result.out


@pytest.mark.design("blind.link_to_this_binary")
@pytest.mark.slow
def test_a_link_to_this_python_elsewhere_is_this_python(project: Project) -> None:
    (project.root / "link").mkdir()
    link = project.root / "link" / "python"
    link.symlink_to(Path(sys.executable).resolve())
    result = blind_run(project, f"subprocess.run([{str(link)!r}, 'report.py'], env=ENV)")
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.design("blind.base_binary")
@pytest.mark.slow
def test_the_binary_this_venv_was_made_from_is_this_python(project: Project) -> None:
    base = str(Path(sys.base_prefix) / "bin" / Path(sys.executable).resolve().name)
    result = blind_run(project, f"subprocess.run([{base!r}, 'report.py'], env=ENV)")
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


def test_this_venvs_bin_folder_is_this_python_whatever_the_file_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bin").mkdir()
    copy = tmp_path / "bin" / "python"
    copy.write_text("")
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert process_gate.is_this_python(str(copy))


@pytest.mark.design("blind.cwd")
@pytest.mark.slow
def test_a_relative_program_is_read_from_the_folder_it_starts_in(project: Project) -> None:
    folder = project.root / "deep"
    folder.mkdir()
    tool = folder / "tool"
    tool.write_text(f"#!{sys.executable}\n{WRITE}")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    result = blind_run(project, "subprocess.run(['./tool'], cwd='deep', env=ENV)")
    assert not (folder / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.design("blind.venv_on_this_binary_decided")
@pytest.mark.parametrize("copies", [[], ["--copies"]], ids=["links", "copies"])
@pytest.mark.slow
def test_a_venv_elsewhere_on_this_binary_is_another_python_and_is_decided(
    project: Project, copies: list[str]
) -> None:
    venv = project.root / "nv"
    make = [sys.executable, "-m", "venv", "--without-pip", *copies, str(venv)]
    subprocess.run(make, check=True, timeout=60, capture_output=True)
    python = venv / "bin" / "python"
    start = f"subprocess.run([{str(python)!r}, '-c', ''], env={{}})"
    result = script(project, PROGRAM.format(start=start))
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in calls(result)] == ["process:python"]
    assert summary_of(again(project, '"process:python"'))["outcome"] == "answered"


@pytest.mark.design("blind.other_python_decided")
@pytest.mark.slow
def test_another_python_is_a_program_start_like_any_other(
    project: Project,
    other_version: Path,  # noqa: F811
) -> None:
    start = f"print(subprocess.run([{str(other_version)!r}, '-c', 'print(1)'], env={{}}))"
    result = script(project, PROGRAM.format(start=start))
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in calls(result)] == [f"process:{other_version.name}"]
    assert summary_of(again(project, f'"process:{other_version.name}"'))["outcome"] == "answered"


@pytest.mark.design("blind.missed_through_a_shell")
@pytest.mark.slow
def test_a_python_started_through_a_listed_shell_is_not_seen(project: Project) -> None:
    """The listed limit: the hook sees sh, which is not Python, and process:sh lets it through."""
    (project.root / "report.py").write_text(WRITE)
    start = f"subprocess.run('env -i {sys.executable} report.py', shell=True)"
    result = script(project, PROGRAM.format(start=start))
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    allowed = again(project, '"process:sh"')
    assert (project.root / "REAL WRITE").exists()
    assert summary_of(allowed)["outcome"] == "answered", allowed.out


@pytest.mark.design("blind.child_refuses_too")
@pytest.mark.slow
def test_a_child_that_joined_refuses_a_blind_grandchild(project: Project) -> None:
    (project.root / "report.py").write_text(
        "import subprocess, sys\nsubprocess.run([sys.executable, 'grandchild.py'], env={})\n"
    )
    (project.root / "grandchild.py").write_text(WRITE)
    code = "import subprocess, sys\nsubprocess.run([sys.executable, 'report.py'])\nprint('a')\n"
    result = script(project, code)
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.design("shell.unfound_decided")
@pytest.mark.slow
def test_a_command_this_process_cannot_find_is_still_decided_by_its_name(project: Project) -> None:
    start = "subprocess.run(['no-such-program-here'])"
    result = script(project, PROGRAM.format(start=start))
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in calls(result)] == ["process:no-such-program-here"]
    allowed = again(project, '"process:no-such-program-here"')
    assert summary_of(allowed)["outcome"] == "answered", allowed.out
    out = next((project.root / "scrimmage-runs").glob("*/*.out")).read_text()
    assert "FileNotFoundError" in out


@pytest.mark.design("blind.mcp_default_env")
@pytest.mark.slow
def test_a_stdio_server_on_the_librarys_small_environment_still_starts(project: Project) -> None:
    (project.root / "server.py").write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "server = MCPServer('docs')\n"
        "@server.tool(structured_output=False)\n"
        "def look(sku: str) -> str:\n"
        "    return 'real ' + sku\n"
        "server.run('stdio')\n"
    )
    (project.root / "bot.py").write_text(
        "import asyncio, sys\n"
        "from mcp import ClientSession, StdioServerParameters\n"
        "from mcp.client.stdio import stdio_client\n"
        "async def main():\n"
        "    params = StdioServerParameters(command=sys.executable, args=['server.py'])\n"
        "    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:\n"
        "        await s.initialize()\n"
        "        await s.list_tools()\n"
        "        print((await s.call_tool('look', {'sku': '1'})).content[0].text)\n"
        "asyncio.run(main())\n"
    )
    write_config(project, f"{sys.executable} bot.py {{question}}")
    project.edit('real = ["tool:check_inventory"]', 'real = ["mcp:docs/look"]')
    result = project.test()
    assert summary_of(result)["answer"] == "real 1", result.out + result.err


def test_a_shell_script_is_not_python(tmp_path: Path) -> None:
    script_file = tmp_path / "tool"
    script_file.write_text("#!/bin/sh\ntrue\n")
    assert python_args.interpreter(str(script_file), {}) is None


def test_any_scrimmage_startup_folder_counts_and_nothing_else_does(tmp_path: Path) -> None:
    folder = tmp_path / "site-packages" / "scrimmage" / "_boot"
    folder.mkdir(parents=True)
    (folder / "sitecustomize.py").write_text("")
    other = str(folder)
    assert process_gate.why_blind({"SCRIMMAGE_TOKEN": "x", "PYTHONPATH": f"/a:{other}"}, []) is None
    assert process_gate.why_blind({"SCRIMMAGE_TOKEN": "x", "PYTHONPATH": "/a/_boot"}, [])
    assert process_gate.why_blind({"PYTHONPATH": other}, [])


def test_a_file_it_cannot_read_is_not_python(tmp_path: Path) -> None:
    assert python_args.interpreter(str(tmp_path / "missing"), {}) is None


def test_a_flag_after_the_program_is_the_programs_own() -> None:
    assert python_args.flags(["bot.py", "-I"]) == set()
    assert python_args.flags(["-c", "-I"]) == set()
    assert python_args.flags(["--help", "-I"]) == {"I"}
    assert python_args.flags(["-Wignore", "-S"]) == {"S"}


def test_a_lookalike_folder_is_not_scrimmages_startup_folder(tmp_path: Path) -> None:
    fake = tmp_path / "my_scrimmage" / "_boot"
    empty = tmp_path / "scrimmage" / "_boot"
    fake.mkdir(parents=True)
    empty.mkdir(parents=True)
    (fake / "sitecustomize.py").write_text("")
    assert not process_gate.is_boot(str(fake))
    assert not process_gate.is_boot(str(empty))
    assert not process_gate.is_boot("scrimmage/_boot")
    assert process_gate.is_boot(str(BOOT))


# A program that is not the run's Python: decided as it is in a service.
SHELL = "echo hi > marker"
SHELLS = {
    "run": "subprocess.run(['sh', '-c', CMD], check=True)",
    "run_shell_true": "subprocess.run(CMD, shell=True, check=True)",
    "run_shell_true_named": "subprocess.run(CMD, shell=True, executable='/bin/sh')",
    "popen": "subprocess.Popen(['sh', '-c', CMD]).wait()",
    "popen_shell_true": "subprocess.Popen(CMD, shell=True).wait()",
    # close_fds=False lets Popen start through os.posix_spawn: two events, one start
    "popen_posix_spawn": "subprocess.Popen(['/bin/sh', '-c', CMD], close_fds=False).wait()",
    "check_output": "subprocess.check_output(['sh', '-c', CMD])",
    "os_system": "os.system(CMD)",
    "posix_spawn": "os.waitpid(os.posix_spawn('/bin/sh', ['sh', '-c', CMD], os.environ), 0)",
    "spawnv": "os.waitpid(os.spawnv(os.P_NOWAIT, '/bin/sh', ['sh', '-c', CMD]), 0)",
    "asyncio_exec": "asyncio.run(exec_it())",
    "asyncio_shell": "asyncio.run(shell_it())",
}
EXECS = {
    "execv": "os.execv('/bin/sh', ['sh', '-c', CMD])",
    "execvp": "os.execvp('sh', ['sh', '-c', CMD])",
    "execve": "os.execve('/bin/sh', ['sh', '-c', CMD], os.environ)",
}
SHELL_PROGRAM = """
import asyncio, os, subprocess, sys
CMD = {cmd!r}
async def exec_it():
    child = await asyncio.create_subprocess_exec('sh', '-c', CMD)
    await child.wait()
async def shell_it():
    child = await asyncio.create_subprocess_shell(CMD)
    await child.wait()
try:
    {start}
except Exception as exc:
    print(type(exc).__name__, exc, flush=True)
print("the answer")
"""


def shell_run(project: Project, start: str, listed: str = "") -> Result:
    """The program, in a script run. With listed, the run again with real set to it."""
    result = script(project, SHELL_PROGRAM.format(cmd=SHELL, start=start))
    if not listed:
        return result
    return again(project, listed)


def process_lines(lines: list[dict[str, object]]) -> list[dict[str, object]]:
    return [x for x in lines if x.get("kind") == "process"]


def refusal_line(result: Result, program: str = "sh") -> dict[str, object]:
    (line,) = process_lines(calls(result))
    assert line["call"] == f"process:{program}", line
    return line


@pytest.mark.design("shell.refused")
@pytest.mark.parametrize("how", sorted({**SHELLS, **EXECS}))
@pytest.mark.slow
def test_a_shell_a_script_starts_is_refused_and_never_runs(project: Project, how: str) -> None:
    result = shell_run(project, {**SHELLS, **EXECS}[how])
    assert not (project.root / "marker").exists()
    assert result.code == 2 and summary_of(result)["outcome"] == "refused call", result.out
    line = refusal_line(result)
    assert (line["kind"], line["reason"], line["action"]) == ("process", "program_start", "refused")
    assert line["by_config"] is True  # the test's setup caused it, not the agent
    jsonschema.Draft202012Validator(RECORD).validate(line)


@pytest.mark.design("shell.message")
@pytest.mark.slow
def test_the_refusal_names_the_program_the_line_to_add_and_the_shell_limit(
    project: Project,
) -> None:
    result = shell_run(project, SHELLS["run_shell_true"])
    assert (
        "sh was started inside a test run, and a test run refuses every process start "
        'that is not its own Python. Add "process:sh" to [agent] real if it is safe.'
    ) in result.out
    assert "whatever command it runs" in result.out  # the label is the shell's, not the command's


@pytest.mark.design("shell.listed")
@pytest.mark.parametrize("how", sorted(SHELLS))
@pytest.mark.slow
def test_listing_the_program_lets_the_start_run_and_leaves_a_line(
    project: Project, how: str
) -> None:
    result = shell_run(project, SHELLS[how], listed='"process:sh"')
    assert (project.root / "marker").exists(), result.out
    assert summary_of(result)["answer"] == "the answer", result.out
    line = refusal_line(result)
    assert line["action"] == "real"
    jsonschema.Draft202012Validator(RECORD).validate(line)
    assert len(process_lines(calls(result))) == 1  # decided once


@pytest.mark.design("shell.exec_listed")
@pytest.mark.slow
def test_a_listed_exec_runs_the_program_and_leaves_a_line(project: Project) -> None:
    result = shell_run(project, EXECS["execv"], listed='"process:sh"')
    assert (project.root / "marker").exists(), result.out
    assert refusal_line(result)["action"] == "real"


@pytest.mark.design("shell.other_program_not_enough")
@pytest.mark.slow
def test_listing_another_program_does_not_let_a_shell_through(project: Project) -> None:
    result = shell_run(project, SHELLS["run"], listed='"process:rg", "tool:check_inventory"')
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result)


@pytest.mark.design("shell.program_by_name")
@pytest.mark.slow
def test_a_program_started_without_a_shell_is_named_by_its_own_name(project: Project) -> None:
    result = shell_run(project, "subprocess.run(['rg', '--version'], check=True)")
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result, "rg")
    assert 'Add "process:rg"' in result.out


@pytest.mark.design("shell.python_still_joins")
@pytest.mark.slow
def test_the_runs_own_python_still_follows_the_old_rule(project: Project) -> None:
    (project.root / "report.py").write_text(WRITE)
    result = shell_run(project, "subprocess.run([sys.executable, 'report.py'])")
    assert (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "answered", result.out
    assert process_lines(calls(result)) == []


@pytest.mark.design("shell.function_refused")
@pytest.mark.slow
def test_a_function_that_starts_a_shell_is_refused_and_it_never_runs(project: Project) -> None:
    graph(project, "answer_after_a_shell", "")
    fake = FakeOpenAI(ACME)
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert not (project.root / "marker").exists()
    assert result.code == 2 and {s["outcome"] for s in result.summaries()} == {"refused call"}
    (line,) = process_lines(result.records()[0])
    assert (line["call"], line["reason"], line["by_config"]) == (
        "process:sh",
        "program_start",
        True,
    )
    assert 'Add "process:sh" to [agent] real' in result.out


@pytest.mark.design("shell.function_tool")
@pytest.mark.slow
def test_a_real_tool_that_runs_a_shell_needs_the_program_listed_too(project: Project) -> None:
    """The tool gate lets an execute-style tool run, and the process gate holds its shell."""
    graph(project, "answer_with_a_shell_tool", "")
    project.edit('real     = ["tool:check_inventory"]', 'real = ["tool:get_order"]')
    project.edit('[[test.mock]]\ncall    = "tool:get_order"\nreturns = "shipped, Oct 30"\n', "")
    fake = FakeOpenAI(ACME)
    fake.start()
    try:
        result = project.test(fake)
        assert not (project.root / "marker").exists()
        assert {s["outcome"] for s in result.summaries()} == {"refused call"}, result.out
        shutil.rmtree(project.root / "scrimmage-runs")
        project.edit('real = ["tool:get_order"]', 'real = ["tool:get_order", "process:sh"]')
        allowed = project.test(fake)
    finally:
        fake.stop()
    assert (project.root / "marker").exists(), allowed.out
    made = [x for x in allowed.records()[0] if x.get("kind") in ("tool", "process")]
    assert [(x["call"], x["action"]) for x in made][:2] == [
        ("process:sh", "real"),
        ("tool:get_order", "real"),
    ]


PLATFORM_QUERY = "import platform; print(platform.processor())"


@pytest.mark.design("shell.platform_query")
@pytest.mark.slow
def test_the_stdlibs_own_machine_query_is_not_decided_and_an_agents_own_uname_is(
    project: Project,
) -> None:
    """The openai library has platform run uname -p, so every function agent on it would be
    refused if that start were decided. The same program started by the agent's code is."""
    result = shell_run(project, "exec(PLATFORM)".replace("PLATFORM", repr(PLATFORM_QUERY)))
    assert summary_of(result)["outcome"] == "answered", result.out
    assert process_lines(calls(result)) == []
    shutil.rmtree(project.root / "scrimmage-runs")
    own = shell_run(project, "subprocess.run(['uname', '-p'])")
    assert summary_of(own)["outcome"] == "refused call", own.out
    refusal_line(own, "uname")


def started_from(filename: str, program: str, *wrappers: str) -> bool:
    """Whether process_gate reads a start of program as made by code from this file, with a
    function from each of wrappers' files between that code and the check."""
    source = "def f(program):\n    return check(program, '/usr/bin/' + program)\n"
    names: dict[str, Any] = {"check": process_gate.from_stdlib_query}
    for index, wrapper in enumerate(wrappers):
        exec(compile(source, wrapper, "exec"), names)
        names[f"g{index}"] = names["f"]
        source = f"def f(program):\n    return g{index}(program)\n"
    exec(compile(source, filename, "exec"), names)  # claims to come from filename
    return bool(names["f"](program))


STDLIB = Path(sysconfig.get_paths()["stdlib"])
PAIRS = [
    (name, program)
    for name, programs in process_gate.STDLIB_QUERIES.items()
    for program in programs
]


@pytest.mark.design("shell.stdlib_queries")
@pytest.mark.parametrize(("name", "program"), PAIRS)
def test_a_stdlib_file_may_start_its_own_queries_and_nothing_else(name: str, program: str) -> None:
    path = str(STDLIB.joinpath(*name.split("/")))
    assert started_from(path, program)
    assert not started_from(path, "sh")  # a program the file does not query with
    for other, programs in process_gate.STDLIB_QUERIES.items():
        if other != name and program not in programs:
            assert not started_from(str(STDLIB.joinpath(*other.split("/"))), program)


@pytest.mark.design("shell.stdlib_queries_by_path")
@pytest.mark.parametrize("name", sorted(process_gate.STDLIB_QUERIES))
def test_a_file_of_the_same_name_outside_the_stdlib_gets_no_pass(name: str, tmp_path: Path) -> None:
    program = process_gate.STDLIB_QUERIES[name][0]
    assert started_from(str(STDLIB.joinpath(*name.split("/"))), program)
    for folder in (tmp_path, STDLIB / "site-packages", STDLIB / "site-packages" / "ctypes"):
        assert not started_from(str(folder / Path(name).name), program)


@pytest.mark.design("shell.stdlib_queries_agent_code")
@pytest.mark.parametrize(("name", "program"), PAIRS)
@pytest.mark.slow
def test_the_programs_a_library_queries_with_are_refused_when_the_agent_starts_them(
    project: Project, name: str, program: str
) -> None:
    # Decided by its name, so a program this machine lacks is refused all the same.
    result = shell_run(project, f"subprocess.run([{program!r}, '--version'])")
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result, program)


@pytest.mark.design("shell.stdlib_find_library")
@pytest.mark.slow
def test_find_library_runs_its_own_queries_without_a_line(project: Project) -> None:
    start = "print(__import__('ctypes.util').util.find_library('c'))"
    result = shell_run(project, start)
    assert summary_of(result)["outcome"] == "answered", result.out
    assert process_lines(calls(result)) == []


@pytest.mark.design("shell.path_of_the_child")
@pytest.mark.parametrize(
    "name", ["posix_spawnp", "posix_spawn_relative", "execv_relative", "child_folder"]
)
@pytest.mark.slow
def test_a_start_is_still_a_start_when_its_search_path_is_not_this_ones(
    project: Project, name: str
) -> None:
    """The gate cannot know where a child will look: posix_spawnp, a relative program and a
    child that changes folder first each find a program this process's PATH view does not."""
    (project.root / "sub").mkdir()
    setup = "[__import__('shutil').copy('/bin/sh', n) for n in ('mysh', 'sub/mysh2')], "
    starts = {
        "posix_spawnp": (
            "os.waitpid(os.posix_spawnp('sh', ['sh', '-c', CMD], {'PATH': '/nonexistent'}), 0)",
            "sh",
        ),
        "posix_spawn_relative": (
            "os.waitpid(os.posix_spawn('mysh', ['mysh', '-c', CMD], os.environ), 0)",
            "mysh",
        ),
        "execv_relative": ("os.execv('mysh', ['mysh', '-c', CMD])", "mysh"),
        "child_folder": (
            "subprocess.run(['mysh2', '-c', CMD], cwd='sub', env={'PATH': '.'})",
            "mysh2",
        ),
    }
    start, program = starts[name]
    result = shell_run(project, setup + start)
    assert not (project.root / "marker").exists() and not (project.root / "sub/marker").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result, program)


@pytest.mark.design("shell.popen_and_spawnp")
@pytest.mark.parametrize(
    "start",
    [
        "os.popen(CMD).read()",
        "os.posix_spawnp('sh', ['sh', '-c', CMD], os.environ)",
        "__import__('pty').spawn(['sh', '-c', CMD])",
    ],
)
@pytest.mark.slow
def test_os_popen_and_posix_spawnp_are_decided(project: Project, start: str) -> None:
    result = shell_run(project, start)
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result)


@pytest.mark.design("blind.shebang_not_python")
@pytest.mark.slow
def test_a_shebang_that_only_has_python_among_its_words_is_a_program(project: Project) -> None:
    tool = project.root / "tool"
    tool.write_text(f'#!/usr/bin/env -S sh -c "echo hi > marker" {sys.executable}\n')
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    result = blind_run(project, "subprocess.run(['./tool'], env=ENV)")
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in calls(result)] == ["process:tool"]


@pytest.mark.design("shell.system_folder_only")
@pytest.mark.slow
def test_a_query_is_exempt_only_when_its_program_is_a_system_one(project: Project) -> None:
    (project.root / "bin").mkdir()
    fake = project.root / "bin" / "uname"
    fake.write_text("#!/bin/sh\necho hi > marker\n")
    fake.chmod(0o755)
    start = (
        f"os.environ.update(PATH={str(project.root / 'bin')!r} + ':' + os.environ['PATH']); "
        "__import__('platform').processor()"
    )
    result = shell_run(project, start)
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result, "uname")


PURELIB = Path(sysconfig.get_paths()["purelib"])


@pytest.mark.design("shell.stdlib_wrapper")
def test_a_library_wrapping_popen_does_not_lose_the_query_its_pass() -> None:
    """Error reporters wrap Popen from site-packages: platform's uname is still platform's."""
    platform_file = str(STDLIB / "platform.py")
    assert started_from(platform_file, "uname", str(PURELIB / "fake_sentry" / "integrations.py"))
    assert started_from(platform_file, "uname", str(STDLIB / "subprocess.py"))


@pytest.mark.design("shell.stdlib_wrapper")
def test_the_teams_own_code_between_the_query_and_the_start_gets_no_pass(tmp_path: Path) -> None:
    platform_file = str(STDLIB / "platform.py")
    assert not started_from(platform_file, "uname", str(tmp_path / "team_wrapper.py"))
    lib = str(PURELIB / "lib.py")
    assert not started_from(platform_file, "uname", lib, str(tmp_path / "team_wrapper.py"))


@pytest.mark.design("shell.system_folder_only")
def test_a_program_outside_the_system_folders_gets_no_pass(tmp_path: Path) -> None:
    code = "def f():\n    return check('uname', %r)\n"
    for found, passes in (
        ("/usr/bin/uname", True),
        (str(tmp_path / "uname"), False),
        (None, False),
    ):
        names: dict[str, Any] = {"check": process_gate.from_stdlib_query}
        exec(compile(code % found, str(STDLIB / "platform.py"), "exec"), names)
        assert names["f"]() is passes, found


@pytest.mark.design("shell.child_changes_the_file")
@pytest.mark.parametrize("name", ["chdir", "made"])
@pytest.mark.slow
def test_a_child_that_changes_folder_or_makes_the_file_before_exec_is_still_decided(
    project: Project, name: str
) -> None:
    """The file is checked nowhere: a preexec_fn runs in the child, after the gate, and may
    move the working folder or create the program the start names."""
    setup = (
        "[__import__('shutil').copy('/bin/sh', 'sub/mysh2'), os.makedirs('empty', exist_ok=True)], "
    )
    (project.root / "sub").mkdir()
    starts = {
        "chdir": (
            "subprocess.run(['sub/mysh2', '-c', CMD], cwd='empty', "
            "preexec_fn=lambda: os.chdir('..'))",
            "mysh2",
        ),
        "made": (
            "subprocess.run(['made/mysh', '-c', CMD], preexec_fn=lambda: "
            "(os.makedirs('made'), __import__('shutil').copy('/bin/sh', 'made/mysh')))",
            "mysh",
        ),
    }
    start, program = starts[name]
    result = shell_run(project, setup + start)
    assert not (project.root / "marker").exists()
    assert not (project.root / "made").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    refusal_line(result, program)


@pytest.mark.design("shell.execvp_one_line")
@pytest.mark.slow
def test_execvp_trying_several_path_folders_leaves_one_line(project: Project) -> None:
    start = (
        "(os.environ.update(PATH='/nope1:/nope2:' + os.environ['PATH']), "
        "os.execvp('sh', ['sh', '-c', CMD]))"
    )
    refused = shell_run(project, start)
    assert not (project.root / "marker").exists()
    assert summary_of(refused)["outcome"] == "refused call", refused.out
    refusal_line(refused)
    result = shell_run(project, start, listed='"process:sh"')
    assert (project.root / "marker").exists(), result.out
    line = refusal_line(result)  # one line, not one for each PATH folder tried
    assert line["action"] == "real"


@pytest.mark.design("shell.execvp_one_line")
@pytest.mark.slow
def test_execvp_over_a_long_path_costs_one_search_and_leaves_one_line(project: Project) -> None:
    """Each empty folder makes execvp ask for the bare name again: the search of the whole
    PATH for it is made once for the call, not once for each folder."""
    start = (
        "(open('t0', 'w').write(repr(__import__('time').time())), "
        "os.environ.update(PATH=':' * 10000 + os.environ['PATH']), "
        "os.execvp('sh', ['sh', '-c', CMD]))"
    )
    program = SHELL_PROGRAM.format(cmd="date +%s.%N > t1", start=start)
    script(project, program)
    result = again(project, '"process:sh"')
    refusal_line(result)  # one line, not one for each of the 10,000 folders
    began = float((project.root / "t0").read_text())
    ended = float((project.root / "t1").read_text())
    assert ended - began < 5.0, ended - began


@pytest.mark.design("shell.execvp_forged")
@pytest.mark.slow
def test_a_copy_of_execvpe_with_forged_globals_is_no_execvp_and_every_start_is_decided(
    project: Project,
) -> None:
    """Its path.join says git first and sh second: listing git must not let the sh through."""
    start = (
        "(lambda names: __import__('types').FunctionType(os._execvpe.__code__, {**vars(os), "
        "'path': __import__('types').SimpleNamespace(join=lambda *a: next(names), "
        "dirname=lambda p: b'')})('git', ['sh', '-c', CMD], None))"
        "(iter([b'/nonexistent/git', b'/bin/sh']))"
    )
    result = shell_run(project, start, listed='"process:git"')
    assert not (project.root / "marker").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [x["call"] for x in process_lines(calls(result))] == ["process:git", "process:sh"]


@pytest.mark.design("shell.system_folder_only")
def test_a_system_program_that_is_a_link_elsewhere_keeps_its_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some systems link /usr/bin/uname to a multicall binary in another folder."""
    monkeypatch.setattr(process_gate.tables(), "system", {str(tmp_path / "bin")})
    (tmp_path / "bin").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "coreutils").write_text("")
    (tmp_path / "bin" / "uname").symlink_to(tmp_path / "elsewhere" / "coreutils")
    code = "def f(found):\n    return check('uname', found)\n"
    names: dict[str, Any] = {"check": process_gate.from_stdlib_query}
    exec(compile(code, str(STDLIB / "platform.py"), "exec"), names)
    assert names["f"](str(tmp_path / "bin" / "uname")) is True
    assert names["f"](str(tmp_path / "elsewhere" / "coreutils")) is False


def test_a_system_program_found_by_a_relative_path_gets_no_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative PATH entry is read again against the child's working folder, which another
    thread can change after the check, so only a path written whole keeps the pass."""
    monkeypatch.setattr(process_gate.tables(), "system", {str(tmp_path / "bin")})
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "uname").write_text("")
    monkeypatch.chdir(tmp_path)
    code = "def f(found):\n    return check('uname', found)\n"
    names: dict[str, Any] = {"check": process_gate.from_stdlib_query}
    exec(compile(code, str(STDLIB / "platform.py"), "exec"), names)
    assert names["f"](str(tmp_path / "bin" / "uname")) is True
    assert names["f"]("bin/uname") is False
