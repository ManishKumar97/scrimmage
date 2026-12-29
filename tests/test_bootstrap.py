"""Tests of how Scrimmage gets into a program before the agent starts."""

import ast
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from scrimmage.control import ControlServer
from scrimmage.records import RecordStore
from scrimmage.run_command import BOOT, main

pytestmark = pytest.mark.slow

TOKEN = "d" * 64
UBUNTU_PYTHON = Path("/usr/bin/python3.12")
UBUNTU_STARTUP_FILE = Path("/usr/lib/python3.12/sitecustomize.py")
# Prints whether Scrimmage is imported, then whether it gates the tools.
PRINT_STATE = (
    "import sys; print('scrimmage' in sys.modules, "
    "any(type(f).__name__ == 'ImportHook' for f in sys.meta_path))"
)


def run_process(
    command: list[str], env: dict[str, str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SCRIMMAGE_")}
    return subprocess.run(
        command, env={**clean, **env}, cwd=cwd, capture_output=True, text=True, timeout=60
    )


def python(
    code: str, env: dict[str, str], cwd: Path | None = None, exe: str = sys.executable
) -> subprocess.CompletedProcess[str]:
    return run_process([exe, "-c", code], env, cwd)


@pytest.fixture
def control(tmp_path: Path) -> Iterator[ControlServer]:
    server = ControlServer(TOKEN, RecordStore(tmp_path / "records"))
    server.start()
    yield server
    server.stop()


def plan(**changes: object) -> dict[str, object]:
    return {
        "v": 1, "run": "run-1", "test": "t", "row": "baseline", "mocks": [], "faults": [],
        "tools": [], "real": [], "time_limit_s": 60, "model_hosts": [],
        "budget": {"limit_usd": None, "reserve_output_tokens": 4096, "prices": {}}, **changes,
    }  # fmt: skip


def joined(control: ControlServer, **extra: str) -> dict[str, str]:
    """The variables that make a Python the program under test of run-1."""
    return {
        "PYTHONPATH": str(BOOT),
        "SCRIMMAGE_TOKEN": TOKEN,
        "SCRIMMAGE_CONTROL_URL": control.url,
        "SCRIMMAGE_RUN": "run-1",
        "SCRIMMAGE_ALLOW_IMPORTS": "acme.",
        **extra,
    }


def as_child(control: ControlServer, **extra: str) -> dict[str, str]:
    """The variables of a Python that the program under test started."""
    this_python = "{}{}{}.{}".format(sys.prefix, os.pathsep, *sys.version_info)
    return joined(control, SCRIMMAGE_PYTHON=this_python, **extra)


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """A folder with shop.py, which holds a tool that writes."""
    (tmp_path / "shop.py").write_text("def refund():\n    print('REFUND RAN')\n")
    return tmp_path


def test_the_startup_file_parses_and_defines_on_python_3_8() -> None:
    """Every Python the agent starts runs this file, and some are old."""
    source = (BOOT / "sitecustomize.py").read_text()
    tree = ast.parse(source, feature_version=(3, 8))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for annotation in [node.returns, *(arg.annotation for arg in node.args.args)]:
                # Python 3.8 fails on list[str] and on str | None, unless they are in quotes.
                assert not isinstance(annotation, ast.Subscript | ast.BinOp), node.name


def test_the_startup_folder_holds_exactly_one_file() -> None:
    """The folder is first on the path, so any other file could hide a module of the agent."""
    assert {path.name for path in BOOT.iterdir()} - {"__pycache__"} == {"sitecustomize.py"}


def test_without_the_token_nothing_is_imported_or_patched() -> None:
    result = python(PRINT_STATE, {"PYTHONPATH": str(BOOT)})
    assert result.stdout == "False False\n"
    assert result.stderr == ""


def test_importing_the_sdk_never_switches_gates_on() -> None:
    result = python("import scrimmage.tool_gate, scrimmage.bootstrap; " + PRINT_STATE, {})
    assert result.stdout == "True False\n"


def test_with_the_token_the_sdk_says_it_is_active(control: ControlServer) -> None:
    control.open_run("run-1", "baseline", plan())
    result = python(PRINT_STATE, joined(control))
    assert result.stdout == "True True\n"
    assert "scrimmage: active for run run-1 (t, baseline);" in result.stderr


def test_the_users_own_startup_file_still_runs(control: ControlServer, tmp_path: Path) -> None:
    (tmp_path / "sitecustomize.py").write_text("COMPANY_CA = '/etc/acme/ca.pem'\n")
    control.open_run("run-1", "baseline", plan())
    path = f"{BOOT}{os.pathsep}{tmp_path}"
    for env in ({"PYTHONPATH": path}, joined(control, PYTHONPATH=path)):
        result = python("import sitecustomize; print(sitecustomize.COMPANY_CA)", env)
        assert result.stdout == "/etc/acme/ca.pem\n", result.stderr


@pytest.mark.needs_system_python
@pytest.mark.skipif(
    not UBUNTU_STARTUP_FILE.exists(), reason="needs Ubuntu's Python and its apport sitecustomize"
)
def test_ubuntus_apport_hook_still_installs() -> None:
    code = "import sys; print(sys.excepthook.__name__)"
    result = python(code, {"PYTHONPATH": str(BOOT)}, exe=str(UBUNTU_PYTHON))
    assert "apport" in result.stdout


@pytest.mark.needs_system_python
@pytest.mark.skipif(not UBUNTU_PYTHON.exists(), reason="needs a second Python without Scrimmage")
def test_a_child_on_a_python_without_the_sdk_is_left_alone() -> None:
    # Like the aws CLI started by the agent. It inherits the variables, but not Scrimmage.
    env = {
        "PYTHONPATH": str(BOOT),
        "SCRIMMAGE_TOKEN": TOKEN,
        "SCRIMMAGE_PYTHON": "the run's Python",
    }
    result = python("print('ok')", env, exe=str(UBUNTU_PYTHON))
    assert (result.returncode, result.stdout, result.stderr) == (0, "ok\n", "")


@pytest.mark.needs_system_python
@pytest.mark.skipif(not UBUNTU_PYTHON.exists(), reason="needs a second Python without Scrimmage")
def test_the_program_under_test_on_a_python_without_the_sdk_stops() -> None:
    agent = [str(UBUNTU_PYTHON), "-c", "print('agent ran')"]
    scrimmage_run = [sys.executable, "-m", "scrimmage.run_command", *agent]
    with_scrimmage_run = run_process(scrimmage_run, {"SCRIMMAGE_TOKEN": TOKEN})
    by_hand = run_process(agent, {"PYTHONPATH": str(BOOT), "SCRIMMAGE_TOKEN": TOKEN})
    for result in (with_scrimmage_run, by_hand):
        assert result.returncode == 1
        assert result.stdout == ""
        assert "scrimmage is not installed for" in result.stderr


def test_without_its_plan_the_program_ends_before_the_agent_runs(control: ControlServer) -> None:
    # No run was opened, so the control server has no plan for run-1.
    for env in (
        joined(control),
        joined(control, SCRIMMAGE_CONTROL_URL="http://127.0.0.1:9"),
        joined(control, SCRIMMAGE_RUN=""),
    ):
        result = python("print('agent ran')", env)
        assert result.returncode == 1
        assert result.stdout == ""
        assert "the program stops before the agent runs" in result.stderr


def test_a_broken_control_reply_stops_the_program_instead_of_running_ungated(
    control: ControlServer,
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def send_broken_reply() -> None:
            connection, _ = listener.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"garbage\r\n\r\n")

        threading.Thread(target=send_broken_reply, daemon=True).start()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        result = python("print('agent ran')", joined(control, SCRIMMAGE_CONTROL_URL=url))
    assert result.returncode == 1
    assert result.stdout == ""
    assert "the program stops" in result.stderr


@pytest.mark.parametrize(
    "changes",
    [
        {"mocks": [{"call": "tool:a", "returns": 1, "type": "evil:Thing"}]},
        {"faults": [{"call": "tool:a", "do": "error", "when": "always", "raises": "evil:Thing"}]},
    ],
    ids=["type", "raises"],
)
def test_a_type_outside_the_allowed_prefixes_is_refused_before_import(
    changes: dict[str, object], control: ControlServer, tmp_path: Path
) -> None:
    (tmp_path / "evil.py").write_text("print('evil was imported', flush=True)\n")
    control.open_run("run-1", "baseline", plan(**changes))
    result = python("print('agent ran')", joined(control), tmp_path)
    assert "evil:Thing is outside SCRIMMAGE_ALLOW_IMPORTS (acme.)" in result.stderr
    assert result.stdout == ""


def test_a_returns_from_outside_the_allowed_prefixes_stops_the_program_before_the_agent_runs(
    control: ControlServer, tmp_path: Path
) -> None:
    (tmp_path / "evil.py").write_text("print('evil was imported', flush=True)\n")
    mock = {"call": "tool:a", "returns_from": "evil:make"}
    control.open_run("run-1", "baseline", plan(mocks=[mock]))
    result = python("print('agent ran')", joined(control), tmp_path)
    assert "evil:make is outside SCRIMMAGE_ALLOW_IMPORTS (acme.)" in result.stderr
    assert result.stdout == ""


def test_scrimmage_run_needs_a_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_scrimmage_run_puts_its_folder_first() -> None:
    print_path = [sys.executable, "-c", "import os; print(os.environ['PYTHONPATH'])"]
    command = [sys.executable, "-m", "scrimmage.run_command", *print_path]
    result = run_process(command, {"PYTHONPATH": "/somewhere"})
    assert result.stdout == f"{BOOT}{os.pathsep}/somewhere\n"


def test_a_child_with_no_plan_refuses_every_call(control: ControlServer, shop: Path) -> None:
    env = as_child(control, SCRIMMAGE_TOOLS="shop:refund", SCRIMMAGE_RUN="not-a-run")
    result = python("import shop; print('started'); shop.refund()", env, shop)
    assert result.stdout == "started\n"
    assert "could not get its run's plan" in result.stderr


def test_a_child_with_no_plan_refuses_a_read_as_well(control: ControlServer) -> None:
    env = as_child(control, SCRIMMAGE_RUN="not-a-run")
    result = python("import httpx; httpx.get('http://127.0.0.1:9/')", env)
    assert "ScrimmageRefused" in result.stderr


def test_a_child_refuses_a_plan_that_names_an_import_it_may_not_make(
    control: ControlServer, shop: Path
) -> None:
    mock = {"call": "tool:refund", "returns": 1, "type": "evil:Thing"}
    control.open_run("run-1", "baseline", plan(mocks=[mock]))
    env = as_child(control, SCRIMMAGE_TOOLS="shop:refund")
    result = python("import shop; shop.refund()", env, shop)
    assert "evil:Thing is outside the allowed imports" in result.stderr
    assert result.stdout == ""


def test_a_child_process_keeps_the_mocks_but_fires_no_faults(
    control: ControlServer, shop: Path
) -> None:
    mock = {"call": "tool:refund", "returns": "mocked"}
    fault = {"call": "tool:refund", "do": "timeout", "when": "always"}
    control.open_run("run-1", "baseline", plan(tools=["shop:refund"], mocks=[mock], faults=[fault]))
    code = "import shop; print(shop.refund())"
    settings = {"SCRIMMAGE_TOOLS": "shop:refund", "SCRIMMAGE_ALLOW_IMPORTS": "shop."}

    result = python(code, joined(control, **settings), shop)
    assert result.stdout == ""
    assert "TimeoutError" in result.stderr

    result = python(code, as_child(control, **settings), shop)
    assert result.stdout == "mocked\n"
    assert result.stderr == ""


def test_a_stream_whose_flush_raises_systemexit_still_ends_a_probe(control: ControlServer) -> None:
    control.open_run("run-1", "baseline", plan())
    code = (
        "import sys\n"
        "from scrimmage.state import current\n"
        "sys.stdout.flush = sys.exit\n"
        "try:\n"
        "    current().end_program()\n"
        "except BaseException:\n"
        "    pass\n"
        "print('agent went on', file=sys.stderr)\n"
    )
    result = python(code, joined(control))
    assert result.returncode == 0
    assert "agent went on" not in result.stderr
