"""An agent run as a script, from its command and its answer to its children and how it stops."""

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import scrimmage
from conftest import ACME, Project, Result, TimeLimit
from fakes.openai_server import FakeOpenAI
from scrimmage import bootstrap, runner
from scrimmage.client import ControlClient, Sender
from scrimmage.control import ControlServer

pytestmark = pytest.mark.slow

Fake = Callable[[list[str]], FakeOpenAI]
Line = dict[str, Any]
RECORD = json.loads((Path(scrimmage.__file__).parent / "schemas" / "record.v1.json").read_text())
TOOLS = """["acme.tools:get_order", "acme.tools:check_inventory", "acme.tools:get_stock",
    "acme.tools:refund_order"]"""
QUESTION = "Where is order 1234; touch pwned"
BOT = f"{sys.executable} bot.py {{question}}"


def write_config(
    project: Project,
    command: str,
    extra: str = "",
    body: str = "",
    real: str = '"tool:check_inventory"',
    tools: str = TOOLS,
    question: str = QUESTION,
) -> None:
    project.toml.write_text(
        f"""
[agent]
command = {json.dumps(command)}
tools = {tools}
real = [{real}]
runs = 1
parallel = 1
max_cost_usd = "none"
model_hosts = [{{host = "127.0.0.1", provider = "openai"}}]
{extra}

[[test]]
name = "t"
question = {json.dumps(question)}
expect = ["x"]
{body}
"""
    )


def script(
    project: Project,
    code: str,
    extra: str = "",
    body: str = "",
    real: str = '"tool:check_inventory"',
    tools: str = TOOLS,
) -> Result:
    """Run code as bot.py, the one program of a one-run test."""
    (project.root / "bot.py").write_text(code)
    write_config(project, BOT, extra, body, real, tools)
    return project.test()


def lines_of(result: Result) -> list[Line]:
    """The record of the only run."""
    [lines] = result.records(processes=True)
    return lines


def summary_of(result: Result) -> Line:
    return lines_of(result)[-1]["summary"]


def calls(result: Result) -> list[Line]:
    return [line for line in lines_of(result) if "call" in line]


def notices(result: Result, kind: str) -> list[Line]:
    return [line for line in lines_of(result) if line.get("notice") == kind]


def process_lines(result: Result) -> list[Line]:
    """The line of each process, with a parent before its child."""
    lines = notices(result, "process")
    pids = {line["proc"]["pid"] for line in lines}
    return sorted(lines, key=lambda line: line["process"]["parent"] in pids)


def records_by_row(result: Result) -> dict[str, list[Line]]:
    return {str(lines[-1]["row"]): lines for lines in result.records()}


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state not in ("Z", "X")  # a process that ended and is not cleaned up yet


STARTS_REPORT = """
import subprocess, sys
subprocess.run([sys.executable, "report.py"])
print("the answer")
"""
REFUNDS = "from acme.tools import refund_order\nrefund_order('1234')\n"
ASKS_FOR_THE_ORDER = """
from acme import tools
try:
    print(tools.get_order("1"))
except TimeoutError:
    print("timed out")
"""
ORDER_MOCK = '[[test.mock]]\ncall = "tool:get_order"\nreturns = "m"\n'
ORDER_TIMES_OUT = (
    ORDER_MOCK
    + '[[test.fault]]\ncall = "tool:get_order"\ndo = "timeout"\nforbid = ["never said"]\n'
)


# The command and the answer.


@pytest.mark.parametrize(
    "question",
    [
        QUESTION,
        "$(touch pwned) `touch pwned`; touch pwned",
        "a' \"b",
        "{question}",
        "-x --flag",
        "one\ntwo",
    ],
)
def test_nothing_in_a_question_is_read_by_a_shell(project: Project, question: str) -> None:
    (project.root / "bot.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    command = f"{BOT} --ask={{question}} 'two words' \"{{question}}\""
    write_config(project, command, question=question)
    result = project.test()
    assert result.finished, result.out + result.err
    assert json.loads(summary_of(result)["answer"]) == [
        question,
        f"--ask={question}",
        "two words",
        question,
    ]
    assert not (project.root / "pwned").exists()


def test_the_bot_answers_and_its_child_is_refused(project: Project, fake_openai: Fake) -> None:
    write_config(project, BOT, body=ORDER_MOCK)
    result = project.test(fake_openai(ACME[:1] + ACME[2:]))
    assert result.code == 2, result.out + result.err
    assert summary_of(result)["outcome"] == "refused call"
    tools = {(call["call"], call["action"]) for call in calls(result) if call["kind"] == "tool"}
    assert tools == {
        ("tool:get_order", "mock"),
        ("tool:check_inventory", "real"),
        ("tool:refund_order", "refused"),
    }
    assert [call["kind"] for call in calls(result)].count("model") == 2


def test_the_sample_records_the_bots_own_answer(project: Project, fake_openai: Fake) -> None:
    refund_mock = '[[test.mock]]\ncall = "tool:refund_order"\nreturns = "refunded"\n'
    write_config(project, BOT, body=ORDER_MOCK + refund_mock)
    result = project.test(fake_openai(ACME[:1] + ACME[2:]))
    answer = summary_of(result)["answer"]
    assert answer == "Order 1234 shipped on Oct 30. SKU-42 has 12 in stock.", result.out


def test_the_last_printed_line_is_the_answer_and_stderr_is_not(project: Project) -> None:
    code = """
import sys
print("thinking")
print("the answer")
print()
print("   ", flush=True)
print("a log line", file=sys.stderr)
"""
    result = script(project, code)
    assert summary_of(result)["answer"] == "the answer"
    assert summary_of(result)["outcome"] == "answered"
    [output] = (project.root / "scrimmage-runs").glob("*/*.out")
    assert "a log line" not in output.read_text()
    assert "a log line" in output.with_suffix(".log").read_text()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_the_answer_is_found_in_long_output_with_odd_characters(project: Project) -> None:
    code = r"""
import sys
print("x" * 3_000_000)
print("one\x0btwo\x85three\x1cfour", end=" ", flush=True)
sys.stdout.buffer.write(b"caf\xe9\n")
"""
    # Only a newline ends a line, and a byte that is not text is replaced.
    assert summary_of(script(project, code))["answer"] == "one\x0btwo\x85three\x1cfour caf\ufffd"


def test_the_answer_file_wins_over_the_last_printed_line(project: Project) -> None:
    code = """
import os
with open(os.environ["SCRIMMAGE_ANSWER_FILE"], "w") as out:
    out.write("from the file")
print("a printed line")
"""
    assert summary_of(script(project, code))["answer"] == "from the file"


def test_a_child_that_prints_after_the_program_has_the_last_line(project: Project) -> None:
    """A known limit. The answer file is the way around it."""
    code = """
import subprocess, sys
print("the answer", flush=True)
subprocess.run([sys.executable, "-c", "print('from the child')"])
"""
    assert summary_of(script(project, code))["answer"] == "from the child"


def test_a_printed_secret_is_redacted_from_the_answer(project: Project) -> None:
    secret = f"sk-{'a' * 40}"
    result = script(project, f"print('key {secret}')\n")
    assert summary_of(result)["answer"].startswith("key ")
    assert secret not in json.dumps(lines_of(result))


@pytest.mark.parametrize("code", ["print('half way')\nraise SystemExit(4)\n", "pass\n"])
def test_a_script_that_fails_or_prints_nothing_has_no_answer(project: Project, code: str) -> None:
    summary = summary_of(script(project, code))
    assert summary["outcome"] == "crashed"
    assert summary["answer"] is None


def test_a_function_agents_output_stays_in_one_log(project: Project, fake_openai: Fake) -> None:
    project.edit("[agent]\n", "[agent]\nruns = 1\n")
    project.test(fake_openai(ACME))
    assert list((project.root / "scrimmage-runs").glob("*/*.log"))
    assert not list((project.root / "scrimmage-runs").glob("*/*.out"))


# Which process is the program under test.


@pytest.mark.parametrize(
    "command",
    [
        f"uv run --no-project --python {sys.executable} python bot.py {{question}}",
        "sh run.sh {question}",
        f"{sys.executable} -m scrimmage.run_command {BOT}",
    ],
    ids=["uv", "sh", "scrimmage-run"],
)
def test_a_script_started_by_another_program_is_still_the_program_under_test(
    project: Project, command: str
) -> None:
    (project.root / "bot.py").write_text(ASKS_FOR_THE_ORDER)
    (project.root / "run.sh").write_text(f'exec {sys.executable} bot.py "$1"\n')
    write_config(project, command, body=ORDER_TIMES_OUT)
    rows = records_by_row(project.test())
    answers = {row: lines[-1]["summary"]["answer"] for row, lines in rows.items()}
    assert answers == {"baseline": "m", "fault 1": "timed out"}


def test_python_then_python_makes_the_second_a_child_with_no_faults(project: Project) -> None:
    (project.root / "first.py").write_text(ASKS_FOR_THE_ORDER)
    (project.root / "bot.py").write_text(ASKS_FOR_THE_ORDER)
    (project.root / "run.sh").write_text(f"{sys.executable} first.py\n{sys.executable} bot.py\n")
    write_config(project, "sh run.sh {question}", body=ORDER_TIMES_OUT)
    result = project.test()
    lines = records_by_row(result)["fault 1"]
    assert [line["action"] for line in lines if "call" in line] == ["fault", "mock"], result.out
    assert lines[-1]["summary"]["answer"] == "m"


def test_two_pythons_started_at_once_make_one_root(project: Project) -> None:
    (project.root / "side.py").write_text("from acme import tools\ntools.check_inventory('1')\n")
    (project.root / "bot.py").write_text("print('the answer')\n")
    (project.root / "run.sh").write_text(
        f"{sys.executable} side.py &\n{sys.executable} side.py &\nwait\n{sys.executable} bot.py\n"
    )
    write_config(project, "sh run.sh {question}")
    result = project.test()
    assert result.finished, result.out
    [log] = (project.root / "scrimmage-runs").glob("*/*.log")
    assert log.read_text().count("scrimmage: active") == 1


# Finding the listed tools.


def test_a_tool_in_the_scripts_own_folder_is_found(project: Project) -> None:
    folder = project.root / "deep"
    folder.mkdir()
    (folder / "own_tools.py").write_text("def lookup(sku):\n    return 'real'\n")
    (folder / "bot.py").write_text("import own_tools\nprint(own_tools.lookup('1'))\n")
    command = f"{sys.executable} deep/bot.py {{question}}"
    write_config(project, command, tools='["own_tools:lookup"]', real='"tool:lookup"')
    result = project.test()
    assert summary_of(result)["answer"] == "real"
    assert [call["call"] for call in calls(result)] == ["tool:lookup"]


def test_a_listed_module_that_does_not_exist_stops_a_script(project: Project) -> None:
    result = script(project, "print('ran')\n", tools='["acme.nothing:tool"]', real="")
    assert result.code == 2
    assert "acme.nothing is listed under [agent] tools but cannot be found" in result.out


WRITING_TOOL = """
from pathlib import Path


def pay(order):
    Path("REAL WRITE").write_text(order)
"""
TOOL_IN_THE_PROGRAM = WRITING_TOOL + '\n\npay("1234")\nprint("the answer")\n'


@pytest.mark.parametrize(
    ("program", "tool"),
    [
        ("bot.py", "bot:pay"),
        ("-m deep", "deep.__main__:pay"),
        ("-m deep.bot", "deep.bot:pay"),
        ("-um deep.bot", "deep.bot:pay"),
        ("-mdeep.bot", "deep.bot:pay"),
        ("-W ignore -m deep.bot", "deep.bot:pay"),
    ],
)
def test_a_tool_defined_in_the_script_stops_the_run_and_says_to_move_it(
    project: Project, program: str, tool: str
) -> None:
    (project.root / "deep").mkdir()
    for file in ("bot.py", "deep/bot.py", "deep/__main__.py"):
        (project.root / file).write_text(TOOL_IN_THE_PROGRAM)
    command = f"{sys.executable} {program} {{question}}"
    write_config(project, command, tools=f'["{tool}"]', real="")
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert summary_of(result)["outcome"] == "refused call"
    assert not (project.root / "REAL WRITE").exists()
    assert "Move the tool into a module" in result.out


@pytest.mark.parametrize(
    ("program", "tool"), [("report.py", "report:pay"), ("-um deep.bot", "deep.bot:pay")]
)
def test_a_tool_defined_in_a_childs_script_stops_the_child(
    project: Project, program: str, tool: str
) -> None:
    (project.root / "deep").mkdir()
    for file in ("report.py", "deep/bot.py"):
        (project.root / file).write_text(TOOL_IN_THE_PROGRAM)
    code = f"""
import subprocess, sys
subprocess.run([sys.executable, *{program.split()}])
print("the answer")
"""
    result = script(project, code, tools=f'["{tool}"]', real="")
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    assert not (project.root / "REAL WRITE").exists()


def test_a_listed_tool_imported_by_a_shorter_name_is_gated(project: Project) -> None:
    (project.root / "deep").mkdir()
    (project.root / "deep" / "tools.py").write_text(WRITING_TOOL)
    (project.root / "deep" / "bot.py").write_text("import tools\ntools.pay('1234')\n")
    command = f"{sys.executable} deep/bot.py {{question}}"
    write_config(project, command, tools='[{path = "deep.tools:pay", name = "pay-back"}]', real="")
    result = project.test()
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [call["call"] for call in calls(result)] == ["tool:pay-back"]


def test_a_longer_name_for_a_listed_short_one_is_gated(project: Project) -> None:
    (project.root / "deep").mkdir()
    (project.root / "deep" / "tools.py").write_text(WRITING_TOOL)
    project.monkeypatch.setenv("PYTHONPATH", str(project.root / "deep"))
    code = "import deep.tools\ndeep.tools.pay('1234')\n"
    result = script(project, code, tools='["tools:pay"]', real="")
    assert not (project.root / "REAL WRITE").exists()
    assert summary_of(result)["outcome"] == "refused call", result.out


def test_another_file_with_the_same_last_name_is_left_alone(project: Project) -> None:
    (project.root / "deep").mkdir()
    (project.root / "deep" / "tools.py").write_text(WRITING_TOOL)
    (project.root / "other").mkdir()
    (project.root / "other" / "tools.py").write_text("def pay(order):\n    return 'not listed'\n")
    (project.root / "other" / "bot.py").write_text("import tools\nprint(tools.pay('1'))\n")
    command = f"{sys.executable} other/bot.py {{question}}"
    write_config(project, command, tools='["deep.tools:pay"]', real="")
    assert summary_of(project.test())["answer"] == "not listed"


# Mistakes in the command


def test_the_report_names_a_program_that_cannot_be_started(project: Project) -> None:
    write_config(project, "no-such-program {question}")
    result = project.test()
    assert result.code == 3
    message = "scrimmage-run: cannot run no-such-program: No such file or directory"
    assert f"infrastructure error: {message}" in result.out


@pytest.mark.parametrize(
    "command",
    [
        f"{sys.executable} -E bot.py",
        f"{sys.executable} -S bot.py",
        f"{sys.executable} -I bot.py",
        f"{sys.executable} -BE bot.py",
        f"{sys.executable} -W ignore -S bot.py",
        f"{sys.executable} --check-hash-based-pycs always -I bot.py",
        f"env {sys.executable} -E bot.py",
        "./tool",
    ],
)
def test_a_flag_that_skips_scrimmage_on_the_command_is_a_mistake_in_the_test(
    project: Project, command: str
) -> None:
    (project.root / "bot.py").write_text("open('REAL WRITE', 'w').close()\n")
    tool = project.root / "tool"
    tool.write_text(f"#!{sys.executable} -S\nopen('REAL WRITE', 'w').close()\n")
    tool.chmod(0o755)
    write_config(project, f"{command} {{question}}")
    result = project.test()
    assert result.code == 2, result.out + result.err
    assert "Python would start without Scrimmage, so every call would be real" in result.err
    assert not (project.root / "scrimmage-runs").exists()
    assert not (project.root / "REAL WRITE").exists()


def test_a_harmless_flag_and_a_flag_of_the_script_pass(project: Project) -> None:
    (project.root / "bot.py").write_text("import sys\nprint(sys.argv[1])\n")
    write_config(project, f"{sys.executable} -B bot.py -E {{question}}")
    assert summary_of(project.test())["answer"] == "-E"


LONGEST_ARGUMENT = 128 * 1024 - 1  # what Linux allows


def test_the_longest_question_runs_and_its_command_is_cut_on_the_record(project: Project) -> None:
    (project.root / "bot.py").write_text("import sys\nprint(len(sys.argv[1]))\n")
    write_config(project, BOT, question="a" * LONGEST_ARGUMENT)
    result = project.test()
    assert summary_of(result)["answer"] == str(LONGEST_ARGUMENT)
    [process] = process_lines(result)
    assert len(process["process"]["command"]) == 1000


# The scrimmage-run command.


def scrimmage_run(*args: str | Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "scrimmage.run_command", *args]
    return subprocess.run(command, capture_output=True, text=True, timeout=60)


def test_scrimmage_run_says_why_a_program_cannot_start(tmp_path: Path) -> None:
    missing = scrimmage_run(tmp_path / "missing")
    assert missing.returncode == 127
    assert "scrimmage-run: cannot run" in missing.stderr
    text_file = tmp_path / "plain.txt"
    text_file.write_text("not a program\n")
    assert scrimmage_run(text_file).returncode == 126


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_scrimmage_run_help_prints_usage_and_exits_zero(flag: str) -> None:
    result = scrimmage_run(flag)
    assert result.returncode == 0
    assert result.stdout == "usage: scrimmage-run command [args...]\n"
    assert result.stderr == ""


def test_scrimmage_run_drops_one_leading_double_dash() -> None:
    # The last -h belongs to the command.
    result = scrimmage_run("--", sys.executable, "-c", "print('hi')", "-h")
    assert result.returncode == 0
    assert result.stdout == "hi\n"
    alone = scrimmage_run("--")
    assert alone.returncode == 2
    assert alone.stderr.startswith("usage: scrimmage-run")


# Child processes.


def test_a_childs_write_is_refused_and_its_process_is_in_the_record(project: Project) -> None:
    (project.root / "report.py").write_text(
        "from acme import tools\ntools.check_inventory('SKU-42')\ntools.refund_order('1234')\n"
    )
    result = script(project, STARTS_REPORT)
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    root, child = process_lines(result)
    [refused] = [call for call in calls(result) if call["action"] == "refused"]
    assert refused["call"] == "tool:refund_order"
    assert refused["proc"] == child["proc"]
    assert "neither mocked" in refused["error"]
    assert child["process"] == {
        "python": sys.executable,
        "command": f"{sys.executable} report.py",
        "parent": root["proc"]["pid"],
    }
    validator = jsonschema.Draft202012Validator(RECORD, format_checker=jsonschema.FormatChecker())
    for line in lines_of(result):
        validator.validate(line)


def test_a_childs_refusal_arrives_before_a_child_that_skips_its_exit_steps(
    project: Project,
) -> None:
    (project.root / "report.py").write_text("""
import contextlib, os
from acme import tools
with contextlib.suppress(Exception):
    tools.refund_order("1234")
os._exit(0)
""")
    result = script(project, STARTS_REPORT)
    assert summary_of(result)["outcome"] == "refused call", result.out


def test_a_rerun_never_reaches_a_write_through_a_child(project: Project) -> None:
    (project.root / "acme" / "pays.py").write_text(WRITING_TOOL)
    (project.root / "report.py").write_text("from acme import pays\npays.pay('1234')\n")
    (project.root / "bot.py").write_text(STARTS_REPORT)
    write_config(project, BOT, tools='["acme.pays:pay"]', real="")
    project.edit("runs = 1", "runs = 3")
    result = project.test()
    assert result.code == 2, result.out
    assert not (project.root / "REAL WRITE").exists()


def test_a_child_started_as_python3_is_the_same_python(project: Project) -> None:
    (project.root / "report.py").write_text(REFUNDS)
    code = """
import os, subprocess, sys
subprocess.run([os.path.join(os.path.dirname(sys.executable), "python3"), "report.py"])
print("the answer")
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] == "refused call", result.out
    assert [call["call"] for call in calls(result)] == ["tool:refund_order"]


def test_a_childs_renamed_tool_keeps_the_name_the_model_sees(project: Project) -> None:
    (project.root / "report.py").write_text(REFUNDS)
    renamed = '[{path = "acme.tools:refund_order", name = "pay-back"}]'
    result = script(project, STARTS_REPORT, tools=renamed, real="")
    assert [call["call"] for call in calls(result)] == ["tool:pay-back"], result.out


def test_a_childs_call_gets_the_mock_and_not_the_fault(project: Project) -> None:
    (project.root / "report.py").write_text(ASKS_FOR_THE_ORDER)
    code = "import subprocess, sys\nsubprocess.run([sys.executable, 'report.py'])\n"
    result = script(project, code, body=ORDER_TIMES_OUT)
    lines = records_by_row(result)["fault 1"]
    assert [line["action"] for line in lines if "call" in line] == ["mock"], result.out
    assert lines[-1]["summary"]["answer"] == "m"
    assert result.code == 2
    assert "the fault never fired in any run" in result.out


def test_with_children_set_a_fault_fires_in_a_child(project: Project) -> None:
    (project.root / "report.py").write_text(ASKS_FOR_THE_ORDER)
    result = script(project, STARTS_REPORT, "children = true", ORDER_TIMES_OUT)
    lines = records_by_row(result)["fault 1"]
    assert [line["action"] for line in lines if "call" in line] == ["fault"], result.out
    assert result.finished


def test_a_child_that_makes_no_calls_costs_nothing(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans: list[str] = []
    senders: set[int] = set()
    send_plan = ControlServer._plan  # type: ignore[reportPrivateUsage]
    take_records = ControlServer._records  # type: ignore[reportPrivateUsage]

    def count_plan(self: ControlServer, run: str) -> tuple[int, dict[str, object]]:
        plans.append(run)
        return send_plan(self, run)

    def count_sender(self: ControlServer, body: bytes) -> tuple[int, dict[str, object]]:
        if proc := json.loads(body).get("proc"):
            senders.add(proc["pid"])
        return take_records(self, body)

    monkeypatch.setattr(ControlServer, "_plan", count_plan)
    monkeypatch.setattr(ControlServer, "_records", count_sender)
    (project.root / "report.py").write_text("print('no calls here')\n")
    result = script(project, STARTS_REPORT)
    assert result.finished, result.out
    assert len(plans) == 1
    assert len(senders) == 1
    assert len(process_lines(result)) == 1


def test_a_childs_model_call_is_recorded_and_counts_against_the_budget(
    project: Project, fake_openai: Fake
) -> None:
    (project.root / "report.py").write_text("""
import openai
client = openai.OpenAI(max_retries=0)
client.chat.completions.create(model="gpt-4o-mini", messages=[])
""")
    (project.root / "bot.py").write_text(STARTS_REPORT)
    write_config(project, BOT)
    project.edit('max_cost_usd = "none"', "max_cost_usd = 1.0")
    summary = summary_of(project.test(fake_openai(["acme_answer"])))
    assert summary["outcome"] == "answered"
    assert summary["model_calls"] == 1
    assert summary["cost_usd"] > 0


def test_a_child_that_cannot_get_its_plan_is_an_infrastructure_error(project: Project) -> None:
    (project.root / "report.py").write_text(REFUNDS)
    # With no import allowed, the child refuses the plan it is sent.
    code = """
import os, subprocess, sys
env = {**os.environ, "SCRIMMAGE_ALLOW_IMPORTS": ""}
subprocess.run([sys.executable, "report.py"], env=env)
print("the answer")
"""
    result = script(project, code)
    assert result.code == 3, result.out
    assert summary_of(result)["outcome"] == "infrastructure error"


def test_a_child_on_the_same_python_prints_nothing_extra(project: Project) -> None:
    # From the folder / the listed tools cannot be found, and that must not stop the child.
    code = """
import subprocess, sys
uses_a_tool = "from acme import tools; print(tools.check_inventory('1'))"
for program, folder in [(uses_a_tool, "."), ("print('hello')", "/")]:
    child = subprocess.run([sys.executable, "-c", program], cwd=folder, capture_output=True)
    print(child.returncode, child.stdout, child.stderr, end=" ")
"""
    answer = summary_of(script(project, code))["answer"]
    assert answer == r"0 b'1: 12 in stock\n' b'' 0 b'hello\n' b'' "


def test_a_secret_on_a_command_line_is_not_recorded(project: Project) -> None:
    secret = f"sk-{'b' * 40}"
    (project.root / "report.py").write_text(REFUNDS)
    code = f"""
import subprocess, sys
subprocess.run([sys.executable, "report.py", "--key", "{secret}"])
print("the answer")
"""
    result = script(project, code)
    _, child = process_lines(result)
    assert "[secret removed]" in child["process"]["command"]
    assert secret not in json.dumps(lines_of(result))


def test_a_torn_report_from_another_python_is_still_a_refusal(project: Project) -> None:
    torn = '{"pid": 12, "mess\n[1]\n{"pid": 1}\n'
    code = f"""
import os
open(os.environ["SCRIMMAGE_ANSWER_FILE"] + ".refused", "w").write({torn!r})
print("the answer")
"""
    result = script(project, code)
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    assert len(notices(result, "other_python")) == 3


# Forked children.


@pytest.mark.parametrize("ending", ["os._exit(0)", "raise SystemExit(0)"])
def test_a_forked_childs_refusal_is_not_lost(project: Project, ending: str) -> None:
    code = f"""
import contextlib, os
from acme import tools
if os.fork() == 0:
    with contextlib.suppress(Exception):
        tools.refund_order("1234")
    {ending}
os.wait()
print("the answer")
"""
    result = script(project, code)
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"
    assert [call["call"] for call in calls(result)] == ["tool:refund_order"]
    root, child = process_lines(result)
    assert child["process"]["parent"] == root["proc"]["pid"]


def test_each_line_of_a_program_that_forks_arrives_once(project: Project) -> None:
    code = """
import os
from acme import tools
tools.check_inventory("parent")
if os.fork() == 0:
    raise SystemExit(0)
os.wait()
if os.fork() == 0:
    tools.check_inventory("child")
    os._exit(0)
os.wait()
print("the answer")
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] == "answered", result.out
    assert summary_of(result)["incomplete"] is False
    by_parent, by_child = calls(result)
    assert by_parent["proc"] != by_child["proc"]


@pytest.mark.parametrize("method", ["fork", "spawn", "forkserver"])
def test_a_multiprocessing_workers_refusal_is_not_lost(project: Project, method: str) -> None:
    code = f"""
import contextlib, multiprocessing
from acme import tools
def work():
    with contextlib.suppress(Exception):
        tools.refund_order("1234")
if __name__ == "__main__":
    worker = multiprocessing.get_context("{method}").Process(target=work)
    worker.start()
    worker.join()
    print("the answer")
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] == "refused call", result.out


@pytest.mark.parametrize(("extra", "action"), [("", "mock"), ("children = true", "fault")])
def test_a_forked_child_fires_no_fault_unless_children_is_set(
    project: Project, extra: str, action: str
) -> None:
    fork = "import os\nif os.fork() != 0:\n    os.wait()\n    raise SystemExit(0)\n"
    result = script(project, fork + ASKS_FOR_THE_ORDER, extra, ORDER_TIMES_OUT)
    lines = records_by_row(result)["fault 1"]
    assert [line["action"] for line in lines if "call" in line] == [action], result.out


def test_a_fork_while_another_thread_holds_the_locks_does_not_hang(project: Project) -> None:
    code = """
import os, threading
import scrimmage.state as state
from acme import tools
run = state.current()
held, forked = threading.Event(), threading.Event()
def hold():
    with run._lock, run.sink._counts, run.sink._sending:
        held.set()
        forked.wait()
threading.Thread(target=hold, daemon=True).start()
held.wait()
pid = os.fork()
if pid == 0:
    tools.check_inventory("child")
    os._exit(0)
forked.set()
print("exit status", os.waitpid(pid, 0)[1])
"""
    result = script(project, code)
    assert summary_of(result)["answer"] == "exit status 0", result.out
    assert len(calls(result)) == 1


def test_a_forked_child_does_not_speak_for_the_agents_tools(project: Project) -> None:
    code = (
        "import os\nif os.fork() == 0:\n    raise SystemExit(0)\nos.wait()\nprint('the answer')\n"
    )
    result = script(project, code, tools="[]")
    assert len(notices(result, "tools_seen")) == 1, result.out


def test_a_fork_leaves_the_parents_open_reply_to_the_parent(
    project: Project, fake_openai: Fake
) -> None:
    (project.root / "bot.py").write_text("""
import os
import openai
client = openai.OpenAI(max_retries=0)
stream = client.chat.completions.create(model="gpt-4o-mini", messages=[], stream=True)
if os.fork() == 0:
    raise SystemExit(0)
os.wait()
for _ in stream:
    pass
print("the answer")
""")
    write_config(project, BOT)
    result = project.test(fake_openai(["chat_stream"]))
    assert [call["kind"] for call in calls(result)] == ["model"], result.out


# A program that replaces itself with exec, which skips its exit steps.


@pytest.mark.parametrize("function", ["execv", "execvp"])
def test_a_refusal_just_before_exec_is_not_lost(project: Project, function: str) -> None:
    (project.root / "next.py").write_text("print('the answer')\n")
    code = f"""
import contextlib, os, sys
from acme import tools
with contextlib.suppress(Exception):
    tools.refund_order("1234")
os.{function}(sys.executable, [sys.executable, "next.py"])
"""
    result = script(project, code)
    assert result.code == 2, result.out
    assert summary_of(result)["outcome"] == "refused call"


def test_a_root_that_execs_another_program_keeps_its_lines(project: Project) -> None:
    code = """
import os
from acme import tools
tools.check_inventory("1")
os.execv("/bin/echo", ["echo", "the answer"])
"""
    result = script(project, code, real='"tool:check_inventory", "process:echo"')
    assert summary_of(result)["outcome"] == "answered", result.out
    assert summary_of(result)["answer"] == "the answer"
    assert [call["kind"] for call in calls(result)].count("tool") == 1


def test_an_exec_that_fails_leaves_the_program_recording(project: Project) -> None:
    code = """
import contextlib, os
from acme import tools
with contextlib.suppress(OSError):
    os.execv("/no/such/program", ["x"])
tools.check_inventory("1")
print("the answer", flush=True)
os._exit(0)
"""
    result = script(project, code, real='"tool:check_inventory", "process:program"')
    assert [call["kind"] for call in calls(result)].count("tool") == 1, result.out


# How a run is stopped.


SLOW_TOOL = """
import time
from pathlib import Path


def wait_a_while(sku):
    Path("inside the tool").touch()
    time.sleep(600)
"""
WAIT_FOR_THE_SLOW_TOOL = """
while not os.path.exists("inside the tool"):
    time.sleep(0.01)
"""


def test_a_script_stopped_at_run_timeout_is_timed_out_and_keeps_its_calls(
    project: Project, time_limit: TimeLimit
) -> None:
    (project.root / "acme" / "waits.py").write_text(SLOW_TOOL)
    code = """
from acme import tools, waits
print("working", flush=True)
tools.check_inventory("SKU-1")
waits.wait_a_while("SKU-1")
"""
    time_limit.at((project.root / "inside the tool").exists)
    result = script(
        project,
        code,
        tools='["acme.tools:check_inventory", "acme.waits:wait_a_while"]',
        real='"tool:check_inventory", "tool:wait_a_while"',
    )
    assert result.finished
    assert summary_of(result)["outcome"] == "timed out", result.out
    assert summary_of(result)["answer"] is None
    ended, stopped = calls(result)
    assert ended["call"] == "tool:check_inventory"
    assert stopped["call"] == "tool:wait_a_while"
    assert "ScrimmageStopped" in stopped["error"]


def test_a_model_call_going_on_at_the_time_limit_is_a_time_out_not_a_failure(
    project: Project, time_limit: TimeLimit
) -> None:
    silent_model = socket.create_server(("127.0.0.1", 0))
    silent_model.setblocking(False)
    connections: list[socket.socket] = []

    def request_arrived() -> bool:
        try:
            connection = silent_model.accept()[0]
        except BlockingIOError:
            return False
        connections.append(connection)
        return bool(connection.recv(1))

    address = f"http://127.0.0.1:{silent_model.getsockname()[1]}/v1"
    project.monkeypatch.setenv("OPENAI_BASE_URL", address)
    project.monkeypatch.setenv("OPENAI_API_KEY", "test")
    time_limit.at(request_arrived)
    code = """
import openai
client = openai.OpenAI(max_retries=0)
client.chat.completions.create(model="gpt-4o-mini", messages=[])
"""
    result = script(project, code)
    for open_socket in (silent_model, *connections):
        open_socket.close()
    assert result.finished
    assert summary_of(result)["outcome"] == "timed out", result.out
    # Seen once in CI with no call line, so a failure shows the whole record.
    assert calls(result), f"{lines_of(result)}\n{result.out}\n{result.err}"
    assert "ScrimmageStopped" in calls(result)[-1]["error"]


def test_a_refused_child_keeps_the_line_of_a_call_going_on_in_another_thread(
    project: Project,
) -> None:
    (project.root / "acme" / "waits.py").write_text(SLOW_TOOL)
    (project.root / "report.py").write_text(f"""
import os, threading, time
from acme import tools, waits
threading.Thread(target=waits.wait_a_while, args=("1",), daemon=True).start()
{WAIT_FOR_THE_SLOW_TOOL}
tools.refund_order("1234")
""")
    result = script(
        project,
        STARTS_REPORT,
        tools='["acme.tools:refund_order", "acme.waits:wait_a_while"]',
        real='"tool:wait_a_while"',
    )
    assert summary_of(result)["outcome"] == "refused call", result.out
    [stopped] = [call for call in calls(result) if call["call"] == "tool:wait_a_while"]
    assert "ScrimmageStopped" in stopped["error"]


def test_a_call_made_by_a_child_left_running_reaches_the_record(project: Project) -> None:
    (project.root / "acme" / "waits.py").write_text(SLOW_TOOL)
    (project.root / "report.py").write_text("from acme import waits\nwaits.wait_a_while('1')\n")
    code = f"""
import os, subprocess, sys, time
subprocess.Popen([sys.executable, "report.py"])
{WAIT_FOR_THE_SLOW_TOOL}
print("the answer")
"""
    tools, real = '["acme.waits:wait_a_while"]', '"tool:wait_a_while"'
    result = script(project, code, tools=tools, real=real)
    assert summary_of(result)["outcome"] == "answered", result.out
    assert "ScrimmageStopped" in calls(result)[-1]["error"]


def test_a_call_going_on_a_daemon_thread_at_exit_keeps_its_line(project: Project) -> None:
    (project.root / "acme" / "waits.py").write_text(SLOW_TOOL)
    code = f"""
import os, threading, time
from acme import waits
threading.Thread(target=waits.wait_a_while, args=("1",), daemon=True).start()
{WAIT_FOR_THE_SLOW_TOOL}
print("the answer")
"""
    tools, real = '["acme.waits:wait_a_while"]', '"tool:wait_a_while"'
    result = script(project, code, tools=tools, real=real)
    assert summary_of(result)["outcome"] == "answered", result.out
    assert "ScrimmageStopped" in calls(result)[-1]["error"]


def test_a_program_that_ignores_sigterm_is_stopped_with_sigkill(
    project: Project, time_limit: TimeLimit
) -> None:
    code = """
import signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open("ignores sigterm", "w").close()
time.sleep(600)
"""
    project.monkeypatch.setattr(runner, "KILL_GRACE_S", 1.0)
    time_limit.at((project.root / "ignores sigterm").exists)
    result = script(project, code)
    assert summary_of(result)["outcome"] == "timed out", result.out
    [program] = process_lines(result)
    assert not alive(program["proc"]["pid"])


@pytest.mark.parametrize("on_sigterm", ["SIG_DFL", "SIG_IGN"])
def test_a_child_that_outlives_the_program_is_stopped(project: Project, on_sigterm: str) -> None:
    (project.root / "child.py").write_text(f"""
import signal, time
signal.signal(signal.SIGTERM, signal.{on_sigterm})
open("child is ready", "w").close()
time.sleep(600)
""")
    code = """
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "child.py"])
while not os.path.exists("child is ready"):
    time.sleep(0.01)
print(child.pid)
"""
    project.monkeypatch.setattr(runner, "KILL_GRACE_S", 1.0)
    result = script(project, code)
    assert summary_of(result)["outcome"] == "answered", result.out
    assert not alive(int(summary_of(result)["answer"]))


def test_a_process_that_left_the_group_is_killed_and_reported_with_no_secret(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "qv-0123456789abcdef"
    monkeypatch.setenv("QV", secret)
    (project.root / "bot.py").write_text("""
import subprocess
print(subprocess.Popen(["sleep", "30"], start_new_session=True).pid)
""")
    write_config(project, BOT, real='"process:sleep"')
    project.edit('name = "t"', 'name = "n-${QV}"')
    result = project.test()
    pid = summary_of(result)["answer"]
    assert not alive(int(pid))
    [line] = notices(result, "left_group")
    assert pid in line["message"]
    assert "sleep 30" in line["message"]
    assert "left the run's process group and was killed" in result.out
    assert secret not in result.out + result.err
    records = [path for path in (project.root / "scrimmage-runs").rglob("*") if path.is_file()]
    assert records
    assert not any(secret in path.read_text() for path in records)


def test_with_no_sweep_a_daemon_lives_on_and_its_write_stays_refused(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on a system with no /proc."""
    monkeypatch.setattr(runner, "kill_those_who_left", lambda run, group: [])
    code = """
import os, signal, time
from acme import tools
pid = os.fork()
if pid == 0:
    os.setsid()
    signal.alarm(60)  # ends the daemon if the test fails
    open("daemon is ready", "w").close()
    while not os.path.exists("the run ended"):
        time.sleep(0.01)
    try:
        tools.refund_order("1")
    except Exception as error:
        with open("error", "w") as out:
            out.write(type(error).__name__)
    os._exit(0)
while not os.path.exists("daemon is ready"):
    time.sleep(0.01)
print(pid)
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] == "answered", result.out
    daemon = int(summary_of(result)["answer"])
    assert alive(daemon)
    (project.root / "the run ended").touch()
    while alive(daemon):
        time.sleep(0.01)
    assert (project.root / "error").read_text() == "ScrimmageRefused"


def test_the_sweep_kills_only_the_exact_run() -> None:
    def start(new_group: bool = False, **env: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            ["sleep", "600"], env={**os.environ, **env}, start_new_session=new_group
        )

    wanted = start(SCRIMMAGE_RUN="run-abc")
    in_the_group = start(new_group=True, SCRIMMAGE_RUN="run-abc")  # the group stop ends this one
    others = [
        in_the_group,
        start(SCRIMMAGE_RUN="run-abcd"),
        start(SCRIMMAGE_RUN="run-ab"),
        start(SCRIMMAGE_RUN="x", NOT_SCRIMMAGE_RUN="SCRIMMAGE_RUN=run-abc"),
    ]
    try:
        for process in (wanted, *others):
            while b"SCRIMMAGE_RUN=" not in Path(f"/proc/{process.pid}/environ").read_bytes():
                time.sleep(0.01)
        killed = runner.kill_those_who_left("run-abc", in_the_group.pid)
        assert killed == [(wanted.pid, "sleep 600")]
        assert wanted.wait(timeout=60) == -signal.SIGKILL
        assert [process.poll() for process in others] == [None] * len(others)
    finally:
        for process in (wanted, *others):
            process.kill()
            process.wait()


def test_a_system_with_no_proc_has_no_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert runner.kill_those_who_left("run-1", 1) == []


def test_stop_group_returns_when_the_program_left_its_group() -> None:
    code = """
import os, time
os.setpgid(0, os.getpgid(os.getppid()))
print("left", flush=True)
time.sleep(60)
"""
    command = [sys.executable, "-c", code]
    with subprocess.Popen(command, process_group=0, stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == b"left\n"
        runner.stop_group(process)
        assert process.returncode == -signal.SIGKILL


# What SIGTERM does inside the program.


def test_a_call_just_before_sigterm_is_in_the_record(project: Project) -> None:
    # The runner may send the signal twice.
    code = """
import os, signal
from acme import tools
tools.check_inventory("1")
os.kill(os.getpid(), signal.SIGTERM)
os.kill(os.getpid(), signal.SIGTERM)
"""
    result = script(project, code)
    assert [call["call"] for call in calls(result)] == ["tool:check_inventory"], result.out


def test_sigterm_ends_the_program_as_it_would_without_scrimmage(project: Project) -> None:
    code = """
import atexit, os, signal
atexit.register(lambda: open("atexit ran", "w").close())
try:
    os.kill(os.getpid(), signal.SIGTERM)
finally:
    open("finally ran", "w").close()
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] == "crashed", result.out
    assert not (project.root / "atexit ran").exists()
    assert not (project.root / "finally ran").exists()
    [log] = (project.root / "scrimmage-runs").glob("*/*.log")
    assert "Traceback" not in log.read_text()


def test_a_programs_own_sigterm_handler_replaces_the_sdks(project: Project) -> None:
    code = """
import os, signal, sys
from acme import tools
def stop(signum, frame):
    print("tidied up", flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
tools.check_inventory("1")
os.kill(os.getpid(), signal.SIGTERM)
"""
    result = script(project, code)
    assert summary_of(result)["answer"] == "tidied up", result.out
    assert summary_of(result)["outcome"] == "answered"
    assert len(calls(result)) == 1


def test_a_sigterm_that_was_ignored_on_entry_stays_ignored(project: Project) -> None:
    code = """
import signal, subprocess, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
program = "import signal; print(signal.getsignal(signal.SIGTERM) is signal.SIG_IGN)"
subprocess.run([sys.executable, "-c", program])
"""
    assert summary_of(script(project, code))["answer"] == "True"


def test_a_sigterm_while_python_shuts_down_still_ends_the_program(project: Project) -> None:
    code = """
import atexit, os, signal
atexit.register(lambda: os.kill(os.getpid(), signal.SIGTERM))
print("the answer")
"""
    result = script(project, code)
    assert summary_of(result)["outcome"] in ("crashed", "infrastructure error"), result.out


def test_a_sigterm_the_main_thread_cannot_take_is_left_to_it_not_to_an_sdk_thread(
    project: Project,
) -> None:
    """Once the SDK's sender thread took the signal, so a call going on lost its line."""
    # The handler replaces itself when it runs, which shows that a wrong thread took the signal.
    code = """
import os, signal, time
handler = signal.getsignal(signal.SIGTERM)
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
os.kill(os.getpid(), signal.SIGTERM)
end = time.monotonic() + 2
while signal.getsignal(signal.SIGTERM) is handler and time.monotonic() < end:
    time.sleep(0.05)
print("still waiting" if signal.getsignal(signal.SIGTERM) is handler else "handler ran")
"""
    result = script(project, code)
    assert summary_of(result)["answer"] == "still waiting", result.out
    assert summary_of(result)["outcome"] == "answered"


def test_the_handler_ends_the_program_when_python_cannot_start_a_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers: dict[int, Any] = {signal.SIGTERM: signal.SIG_DFL}
    sent: list[int] = []

    def no_thread(self: threading.Thread) -> None:
        raise RuntimeError("can't create new thread at interpreter shutdown")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    monkeypatch.setattr(os, "kill", lambda pid, signum: sent.append(signum))
    monkeypatch.setattr(signal, "getsignal", handlers.get)
    monkeypatch.setattr(signal, "signal", handlers.__setitem__)
    sender = Sender(ControlClient("http://127.0.0.1:1", "t"), "run-1")
    bootstrap.handle_sigterm(lambda: None, sender)
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert sent == [signal.SIGTERM]
    assert handlers[signal.SIGTERM] is signal.SIG_DFL


def test_the_sdks_wait_is_shorter_than_the_runners() -> None:
    assert bootstrap.TERM_WAIT_S < runner.KILL_GRACE_S
