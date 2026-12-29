"""The Scrimmage MCP server, called the way a coding agent calls it, by the MCP SDK's own client."""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent, indent
from typing import Any, cast

import anyio
import mcp_types as types
import pytest
from mcp import MCPError
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from conftest import EXAMPLE
from fakes.openai_server import FakeOpenAI
from scrimmage import cli, mcp_server
from show_cases import write_folder

pytestmark = [pytest.mark.slow, pytest.mark.anyio]

FakeModel = Callable[..., FakeOpenAI]
SERVER = str(Path(sys.executable).parent / "scrimmage-mcp")
FAKE_KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0"

CONFIG = """\
[agent]
function = "acme.{function}"
tools = ["acme.invoices:get_invoice"]
real = ["tool:get_invoice"]
model_hosts = [{{host = "127.0.0.1", provider = "openai"}}]
runs = {runs}
{settings}

[[test]]
name = "invoice"
question = "Send me the invoice"
expect = ["ok"]
"""
# At this price no call fits under a cap of a few tenths of a cent, so the budget stops the test.
HIGH_PRICE = "prices = {gpt-4o-mini = {input = 10, output = 10}}"

INVOICE_BOT = """
import openai

def get_invoice(order_id):
    return REPLY

def answer(question):
    openai.OpenAI().chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": question}]
    )
    get_invoice(ORDER)
    return "ok"
"""

STUBBORN_BOT = """
import os, signal, time
from pathlib import Path

def ignore_sigterm(question):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(f"ignoring-{os.getpid()}").touch()
    time.sleep(600)

def leave_a_process(question):
    if os.fork() == 0:
        os.setsid()
        os.unsetenv("SCRIMMAGE_MCP_CALL")
        Path("left-behind").touch()
    time.sleep(600)
"""


@dataclass
class Workspace:
    """A project folder with a bot in it, and what a server started there needs."""

    root: Path
    env: dict[str, str]
    log: Path
    startup_code: Path

    @property
    def config(self) -> Path:
        return self.root / "scrimmage.toml"

    def write_config(
        self, function: str = "invoices:answer", settings: str = "", runs: int = 1
    ) -> None:
        self.config.write_text(CONFIG.format(function=function, settings=settings, runs=runs))

    def write_invoice_bot(self, reply: str = "'paid'", order: str = "'1'") -> None:
        code = INVOICE_BOT.replace("REPLY", reply).replace("ORDER", order)
        (self.root / "acme" / "invoices.py").write_text(code)

    def use_model(self, model: FakeOpenAI) -> None:
        self.env.update(OPENAI_BASE_URL=model.base_url, OPENAI_API_KEY="test")

    def patch_server(self, code: str) -> None:
        """Run this code in the server as it starts."""
        self._run_at_startup(f"sys.orig_argv[1:2] == [{SERVER!r}]", code)

    def patch_commands(self, code: str) -> None:
        """Run this code in each scrimmage command the server starts from now on."""
        self._run_at_startup("sys.orig_argv[1:4] == ['-P', '-m', 'scrimmage']", code)

    def _run_at_startup(self, condition: str, code: str) -> None:
        body = indent(dedent(code), "    ")
        self.startup_code.write_text(f"import sys\nif {condition}:\n    pass\n{body}")

    def command_log(self) -> list[str]:
        """The line the server logs for each command it ran."""
        return [line for line in self.log.read_text().splitlines() if ": exit " in line]

    def commands_run(self) -> list[str]:
        return [line.split(": ")[1] for line in self.command_log()]

    def processes(self) -> dict[int, str]:
        """The command line of the server and of everything it started, by process id."""
        mark = f"SCRIMMAGE_TEST_SHIM={self.startup_code}".encode()
        found: dict[int, str] = {}
        for folder in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if mark in (folder / "environ").read_bytes().split(b"\0"):
                    found[int(folder.name)] = (folder / "cmdline").read_text()
        return found


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Workspace]:
    root = tmp_path / "acme-bot"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("__pycache__"))
    startup_code = tmp_path / "startup.py"
    startup_code.touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCRIMMAGE_")}
    env["PYTHONPATH"] = str(Path(__file__).parent / "mcp_shim")
    env["SCRIMMAGE_TEST_SHIM"] = str(startup_code)
    space = Workspace(root, env, tmp_path / "server.log", startup_code)
    space.write_invoice_bot()
    space.write_config()
    (root / "acme" / "stubborn.py").write_text(STUBBORN_BOT)
    yield space
    for pid in space.processes():  # only a failed test leaves any
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


@contextlib.asynccontextmanager
async def connect(
    workspace: Workspace, *options: str, config: str = "scrimmage.toml", command: str = SERVER
) -> AsyncIterator[ClientSession]:
    server = StdioServerParameters(
        command=command,
        args=["--config", config, *options],
        env=workspace.env,
        cwd=workspace.root,
    )
    with workspace.log.open("a") as log:
        async with (
            stdio_client(server, errlog=log) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session


async def wait_until(ready: Callable[[], bool]) -> None:
    with anyio.fail_after(120):
        while not ready():
            await anyio.sleep(0.05)


@contextlib.asynccontextmanager
async def running_test(
    workspace: Workspace, session: ClientSession, marker: str = "hanging"
) -> AsyncIterator[None]:
    """Call the test tool, enter the block once its agent is running, and cancel the call after."""

    async def call_test() -> None:
        with contextlib.suppress(MCPError):  # raised when the server exits first
            await session.call_tool("test", {})

    async with anyio.create_task_group() as group:
        group.start_soon(call_test)
        await wait_until(lambda: any(workspace.root.glob(marker)))
        yield
        group.cancel_scope.cancel()


def texts(result: types.CallToolResult) -> list[str]:
    return [block.text for block in result.content if isinstance(block, types.TextContent)]


def document(result: types.CallToolResult) -> dict[str, Any]:
    return cast(dict[str, Any], result.structured_content)


def guard(result: types.CallToolResult) -> dict[str, Any]:
    return cast(dict[str, Any], result.meta)["scrimmage/guard"]


READS_ONLY = {"readOnlyHint": True, "openWorldHint": False}
SPENDS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}
DRAFTS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
HINTS = {
    "check": READS_ONLY,
    "test": SPENDS,
    "record": SPENDS,
    "init": DRAFTS,
    "show": READS_ONLY,
}


async def test_the_setup_in_the_docs_starts_the_server_and_lists_its_tools(
    workspace: Workspace, pytestconfig: pytest.Config
) -> None:
    page = (pytestconfig.rootpath / "docs" / "mcp-server.md").read_text()
    client_config = json.loads(page.split("```json\n")[1].split("```")[0])
    setup = client_config["mcpServers"]["scrimmage"]
    assert setup["type"] == "stdio"
    option, config, *options = setup["args"]
    assert option == "--config"
    commands = workspace.root / ".venv" / "bin"
    commands.mkdir(parents=True)
    (commands / "scrimmage-mcp").symlink_to(SERVER)

    command = str(workspace.root / setup["command"])
    async with connect(workspace, *options, config=config, command=command) as session:
        assert session.server_info and session.server_info.name == "scrimmage"
        assert session.instructions == mcp_server.INSTRUCTIONS
        tools = (await session.list_tools()).tools

    assert [tool.name for tool in tools] == list(HINTS)
    for tool in tools:
        assert tool.annotations
        assert tool.annotations.model_dump(by_alias=True, exclude_none=True) == HINTS[tool.name]
        assert tool.description == mcp_server.DESCRIPTIONS[tool.name]
        assert tool.input_schema["additionalProperties"] is False
        assert "required" not in tool.input_schema
        assert tool.output_schema == mcp_server.OUTPUT_SCHEMAS[tool.name]


async def test_probe_runs_only_with_the_server_flag(workspace: Workspace) -> None:
    probe = {"probe": "acme.agent:answer"}

    async with connect(workspace) as session:
        init = next(t for t in (await session.list_tools()).tools if t.name == "init")
        refused = await session.call_tool("init", probe)
    assert "probe" not in init.input_schema["properties"]
    assert refused.is_error
    assert "probe" in texts(refused)[0]
    assert workspace.commands_run() == []

    async with connect(workspace, "--allow-probe", config="draft.toml") as session:
        init = next(t for t in (await session.list_tools()).tools if t.name == "init")
        probed = await session.call_tool("init", probe)
    assert "probe" in init.input_schema["properties"]
    assert init.annotations and init.annotations.open_world_hint is True
    assert document(probed)["exit"] == 0
    assert document(probed)["probe"]["ran"] is True
    assert "probe ran your code" in texts(probed)[0]


# Each option of a command, with the tool input that sets it or the reason there is none.
OPTIONS = {
    "check": {
        "path": "set by --config",
        "--json": "always passed",
        "--service": "never passed, as the server only reads the file",
    },
    "test": {
        "path": "set by --config",
        "--json": "always passed",
        "--records": "never passed, as records stay beside the file",
        "--compare": "compare",
    },
    "record": {
        "path": "set by --config",
        "--json": "always passed",
        "--test": "tests",
        "--refresh": "refresh",
        "--runs": "runs",
    },
    "init": {
        "folder": "folder",
        "--out": "set by --config",
        "--json": "always passed",
        "--example": "never passed, as the server drafts from the agent's code",
        "--probe": "probe",
    },
    "show": {
        "target": "target",
        "--json": "always passed",
        "--run": "run",
        "--compare": "compare",
    },
}


@pytest.mark.parametrize("command", OPTIONS)
def test_every_command_option_is_a_tool_input_or_left_out_for_a_reason(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    usage = capsys.readouterr().out.split("\n\n")[0]
    words = usage.replace("[", " ").replace("]", " ").split()[3:]
    options = {word for word in words if word.startswith("--") or word.islower()}
    assert options - {"-h", "--help", "..."} == set(OPTIONS[command])

    inputs = {value for value in OPTIONS[command].values() if " " not in value}
    schema = mcp_server.input_schema(command, probe=True)
    assert inputs == set(cast(dict[str, object], schema["properties"]))


async def test_the_server_sends_no_telemetry(workspace: Workspace, tmp_path: Path) -> None:
    spans = tmp_path / "spans.txt"
    export_spans = f"""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
    provider = TracerProvider()
    file = open({str(spans)!r}, "w")
    provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(out=file)))
    trace.set_tracer_provider(provider)
    """
    workspace.patch_server(export_spans)
    async with connect(workspace) as session:
        await session.call_tool("check", {})
    assert spans.read_text() == ""

    # The same call gives a span once the server's protection is off, so the test can see one.
    protection_off = """
    from scrimmage import mcp_server
    mcp_server.without_telemetry = lambda server: None
    """
    workspace.patch_server(dedent(export_spans) + dedent(protection_off))
    async with connect(workspace) as session:
        await session.call_tool("check", {})
    assert "tools/call check" in spans.read_text()


async def test_a_records_path_from_one_call_works_in_the_next(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    subfolder = workspace.root / "sub"
    subfolder.mkdir()
    for name in ("acme", "scrimmage.toml"):
        (workspace.root / name).rename(subfolder / name)
    workspace.use_model(fake_openai(["chat_answer"]))

    async with connect(workspace, config="sub/scrimmage.toml") as session:
        tested = await session.call_tool("test", {})
        records = document(tested)["records"]
        shown = await session.call_tool("show", {"target": records})
        compared = await session.call_tool("test", {"compare": records})
        shown_compared = await session.call_tool("show", {"compare": records})
        (workspace.root / "latest").symlink_to(workspace.root / records)
        linked = await session.call_tool("show", {"target": "latest"})

    assert records.startswith("./sub/scrimmage-runs/")
    assert document(shown)["records"] == records
    assert document(compared)["compare"]["earlier"] == records
    assert document(shown_compared)["compare"]["earlier"] == records
    assert document(linked)["exit"] == 2  # show opens no link

    # The result is the saved file, without the full path of the project or the home folder.
    saved = (workspace.root / document(tested)["result_file"]).read_text()
    assert str(workspace.root) in saved
    assert document(tested)["rows"] == json.loads(saved)["rows"]
    received = tested.model_dump_json()
    assert str(workspace.root) not in received
    assert str(Path.home()) not in received


async def test_a_link_swapped_after_the_path_check_cannot_lead_outside(
    workspace: Workspace, tmp_path: Path
) -> None:
    records, _, _ = write_folder(workspace.root)
    outside, _, _ = write_folder(tmp_path / "outside")
    result_file = outside / "result.json"
    result_file.write_text(result_file.read_text().replace("order-status", "OUTSIDE"))
    link = workspace.root / "link"
    link.symlink_to(records.parent)
    workspace.patch_server(f"""
    import os
    import anyio
    open_process = anyio.open_process
    async def swap_then_open(*args, **kwargs):
        os.unlink({str(link)!r})
        os.symlink({str(outside.parent)!r}, {str(link)!r})
        return await open_process(*args, **kwargs)
    anyio.open_process = swap_then_open
    """)

    async with connect(workspace) as session:
        shown = await session.call_tool("show", {"target": f"link/{records.name}/result.json"})
    assert link.resolve() == outside.parent
    assert document(shown)["exit"] == 0
    assert "order-status" in shown.model_dump_json()
    assert "OUTSIDE" not in shown.model_dump_json()


async def test_a_path_outside_the_root_starts_no_command(
    workspace: Workspace, tmp_path: Path
) -> None:
    (workspace.root / "link").symlink_to(tmp_path)
    outside = ["../x", "/etc", "~/x", "link", str(tmp_path / "acme-bot2")]
    malformed = ["-x", "a\x00b", "a\nb", "a\x1bb", "a/" * 512 + "b", "é" * 128]
    async with connect(workspace) as session:
        for path in outside + malformed:
            for tool, argument in (
                ("show", "target"),
                ("show", "compare"),
                ("test", "compare"),
                ("init", "folder"),
            ):
                result = await session.call_tool(tool, {argument: path})
                assert result.is_error, (tool, argument, path)
    assert workspace.commands_run() == []


def test_the_server_starts_only_on_a_config_inside_a_project_folder(
    workspace: Workspace, tmp_path: Path
) -> None:
    (workspace.root / "link").symlink_to(tmp_path)
    for options, named in (
        (["--root", "/", "--config", "etc/x.toml"], "--root"),
        (["--root", str(workspace.config), "--config", "x.toml"], "--root"),
        (["--root", str(tmp_path / "missing"), "--config", "x.toml"], "--root"),
        (["--config", "../outside.toml"], "--config"),
        (["--config", str(tmp_path / "outside.toml")], "--config"),
        (["--config", "link/scrimmage.toml"], "--config"),
        ([], "--config"),
    ):
        result = subprocess.run(
            [SERVER, *options],
            env=workspace.env,
            cwd=workspace.root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 2, options
        assert named in result.stderr.splitlines()[-1], options


async def test_each_tool_gives_one_result_per_exit_code(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.use_model(fake_openai(["chat_answer"]))
    results: dict[tuple[str, int], types.CallToolResult] = {}
    async with connect(workspace) as session:
        call = session.call_tool
        results["check", 0] = await call("check", {})
        results["test", 0] = await call("test", {})
        results["show", 0] = await call("show", {})
        results["test", 2] = await call("test", {"compare": "nowhere"})
        results["show", 2] = await call("show", {"target": "nowhere"})
        results["init", 2] = await call("init", {})  # it never replaces a config

        good_config = workspace.config.read_text()
        workspace.config.write_text(good_config.replace('expect = ["ok"]', 'expect = ["no"]'))
        results["test", 1] = await call("test", {})
        workspace.config.write_text(good_config.replace('name = "invoice"', 'name = ""'))
        results["check", 2] = await call("check", {})
        workspace.config.write_text(good_config)

        results["record", 0] = await call("record", {})
        results["record", 2] = await call("record", {"tests": ["nobody"]})
        workspace.write_invoice_bot(reply="b'%PDF'")  # a mock cannot hold bytes
        results["record", 1] = await call("record", {})

        workspace.patch_commands("""
        from scrimmage import config, init, show
        config.load = init.prepare = show.build = None
        """)
        results["check", 3] = await call("check", {})
        results["init", 3] = await call("init", {})
        results["show", 3] = await call("show", {})
        workspace.patch_commands("")
        workspace.config.unlink()
        results["init", 0] = await call("init", {})
        assert workspace.config.exists()

    workspace.config.write_text(good_config)
    workspace.use_model(fake_openai(["500:error_500"]))
    async with connect(workspace) as session:
        results["test", 3] = await session.call_tool("test", {})
        results["record", 3] = await session.call_tool("record", {})

    for (command, code), result in results.items():
        doc = document(result)
        assert (doc["command"], doc["exit"]) == (command, code), texts(result)
        assert doc["status"] == cli.STATUS[code]
        assert result.is_error is (code in (2, 3)), (command, code)
        summary, as_text = texts(result)
        assert summary.startswith(f"{command}: {doc['status']} (exit {code})")
        assert json.loads(as_text) == doc


@pytest.mark.parametrize(
    "bot",
    [{"reply": f"'paid, ref {FAKE_KEY}'"}, {"order": f"'{FAKE_KEY}'"}],
    ids=["reply", "argument"],
)
async def test_a_secret_in_a_recorded_call_never_reaches_the_client(
    bot: dict[str, str], workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.write_invoice_bot(**bot)
    workspace.use_model(fake_openai(["chat_answer"]))
    # Record never replaces a file the team wrote, so it returns the mocks as text.
    team_file = workspace.root / "scrimmage.recorded.toml"
    team_file.write_text("# the team's own notes\n")

    async with connect(workspace) as session:
        recorded = await session.call_tool("record", {})
    assert document(recorded)["numbers"]["calls_seen"] == 1
    assert "[secret removed]" in document(recorded)["mocks_text"]
    assert FAKE_KEY not in recorded.model_dump_json()
    assert team_file.read_text() == "# the team's own notes\n"


async def test_a_secret_in_a_failed_command_never_reaches_the_client(workspace: Workspace) -> None:
    async with connect(workspace) as session:
        workspace.patch_commands(f"""
        from scrimmage import config
        def fail(path):
            raise RuntimeError("cannot read {FAKE_KEY}")
        config.load = fail
        """)
        failed = await session.call_tool("check", {})
        workspace.patch_commands(f"""
        import os
        sys.stderr.write("Traceback (most recent call last)\\n")
        sys.stderr.write("RuntimeError: {FAKE_KEY} at " + os.getcwd() + "/x" + " y" * 300 + "\\n")
        sys.stderr.flush()
        os._exit(5)
        """)
        crashed = await session.call_tool("check", {})

    assert "cannot read [secret removed]" in document(failed)["infra"][0]["message"]
    assert crashed.is_error and crashed.structured_content is None
    assert "printed no document (exit 5)" in texts(crashed)[0]
    # Only the last line of standard error is passed on, cut to 200 characters.
    last_line = ("RuntimeError: [secret removed] at ./x" + " y" * 300)[:200]
    assert f"standard error: {last_line}\n" in texts(crashed)[0]
    assert "Traceback" not in texts(crashed)[0]
    for output in (failed.model_dump_json(), crashed.model_dump_json(), workspace.log.read_text()):
        assert FAKE_KEY not in output


async def test_the_server_goes_on_after_a_command_prints_junk(workspace: Workspace) -> None:
    async with connect(workspace) as session:
        workspace.patch_commands("print('this is not a document')")
        junk = await session.call_tool("check", {})
        workspace.patch_commands("")
        after = await session.call_tool("check", {})
    assert junk.is_error and junk.structured_content is None
    assert "not JSON" in texts(junk)[0]
    assert document(after)["status"] == "ok"


async def test_a_json_py_in_the_project_does_not_break_a_command(workspace: Workspace) -> None:
    (workspace.root / "json.py").write_text("raise SystemExit('the wrong json was imported')\n")
    async with connect(workspace) as session:
        result = await session.call_tool("check", {})
    assert document(result)["status"] == "ok"


async def test_a_command_cannot_read_the_clients_messages(
    workspace: Workspace, tmp_path: Path
) -> None:
    seen = tmp_path / "stdin.txt"
    workspace.patch_commands(f"""
    import os
    with open({str(seen)!r}, "w") as file:
        file.write(os.readlink("/proc/self/fd/0") + sys.stdin.read())
    """)
    with anyio.fail_after(120):
        async with connect(workspace) as session:
            result = await session.call_tool("check", {})
    assert seen.read_text() == "/dev/null"
    assert document(result)["status"] == "ok"


async def test_a_command_that_floods_standard_error_still_ends(workspace: Workspace) -> None:
    size = 4 * 2**20  # far more than a pipe holds
    workspace.patch_commands(f"sys.stderr.write('x' * {size})")
    with anyio.fail_after(120):
        async with connect(workspace) as session:
            result = await session.call_tool("check", {})
    assert document(result)["status"] == "ok"
    assert f", {size} bytes on standard error" in workspace.log.read_text()


async def test_no_budget_is_refused_before_any_run(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.write_config(settings='max_cost_usd = "none"')
    model = fake_openai([])
    workspace.use_model(model)
    async with connect(workspace) as session:
        for tool in ("test", "record"):
            result = await session.call_tool(tool, {})
            assert result.is_error and result.structured_content is None
            assert "Set max_cost_usd in [agent]" in texts(result)[0]
    assert workspace.commands_run() == ["check", "check"]
    assert model.paths == []


async def test_a_config_with_a_mistake_is_refused_before_any_run(workspace: Workspace) -> None:
    workspace.config.write_text(workspace.config.read_text().replace('"invoice"', '""'))
    async with connect(workspace) as session:
        for tool in ("test", "record"):
            result = await session.call_tool(tool, {})
            assert result.is_error
            assert (document(result)["command"], document(result)["exit"]) == ("check", 2)
            assert f"{tool}: check found problems; nothing was run" in texts(result)[0]
    assert workspace.commands_run() == ["check", "check"]


async def test_a_cap_changed_during_the_call_is_reported(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.write_config(settings=f"max_cost_usd = 0.002\n{HIGH_PRICE}")
    workspace.use_model(fake_openai([]))
    async with connect(workspace) as session:
        same = await session.call_tool("test", {})
        workspace.patch_commands("""
        import atexit, pathlib
        def raise_cap():
            config = pathlib.Path("scrimmage.toml")
            config.write_text(config.read_text().replace("0.002", "0.003"))
        if sys.orig_argv[4] == "check":
            atexit.register(raise_cap)
        """)
        changed = await session.call_tool("test", {})
    assert document(same)["budget_usd"] == 0.002
    assert "the cost cap used" not in texts(same)[0]
    assert document(changed)["budget_usd"] == 0.003
    assert "the cost cap used, $0.003, is not the $0.002 the check found" in texts(changed)[0]


async def test_results_name_the_cap_the_entry_point_and_the_real_calls(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.use_model(fake_openai(["chat_answer"]))
    async with connect(workspace) as session:
        check = await session.call_tool("check", {})
        test = await session.call_tool("test", {})
        record = await session.call_tool("record", {"runs": 2})

    for result in (check, test, record):
        checked = guard(result)
        assert checked["file_max_cost_usd"] == 5.0
        assert checked["entry"] == {"kind": "function", "value": "acme.invoices:answer"}
        assert checked["real"] == ["tool:get_invoice"]
        assert checked["prices"] == {}
        assert checked["session_cap_usd"] == 10.0
        assert checked["checked_by"]["status"] == "ok"
        assert "entry: function acme.invoices:answer" in texts(result)[0]
        assert "real: tool:get_invoice" in texts(result)[0]
    assert "cost cap: $5" in texts(check)[0]
    assert "prices: the shipped prices.toml as of" in texts(check)[0]
    assert "of a $5 cap" in texts(test)[0]
    assert "of a $5 cap" in texts(record)[0]
    assert document(record)["notes"][0]["message"].startswith("2 runs of each of 1 test")


async def test_the_session_ceiling_refuses_the_call_that_could_pass_it(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.write_config(settings=f"max_cost_usd = 0.004\n{HIGH_PRICE}")
    workspace.use_model(fake_openai([]))
    async with connect(workspace, "--max-session-usd", "0.01") as session:
        first = await session.call_tool("test", {})
        second = await session.call_tool("test", {})
        third = await session.call_tool("test", {})

    # A stopped test may have calls in flight, so it counts its whole cap.
    assert document(first)["stopped_by"] == "budget"
    assert document(first)["cost_usd"] == 0.0
    assert guard(first)["session_spent_usd"] == 0.004
    assert "session: spent $0.0040 of $0.01" in texts(first)[0]
    assert guard(second)["session_spent_usd"] == 0.008
    assert third.is_error and third.structured_content is None
    assert "has spent $0.0080 of its $0.01 ceiling" in texts(third)[0]
    assert workspace.commands_run() == ["check", "test", "check", "test", "check"]


async def test_a_spend_that_does_not_finish_counts_its_whole_cap(
    workspace: Workspace, fake_openai: FakeModel
) -> None:
    workspace.write_config(settings=f"max_cost_usd = 0.004\n{HIGH_PRICE}")
    workspace.use_model(fake_openai([]))
    async with connect(workspace) as session:
        stopped = await session.call_tool("record", {})
        workspace.patch_commands("""
        import os
        if sys.orig_argv[4] == "test":
            os._exit(5)
        """)
        crashed = await session.call_tool("test", {})

    # A record that the budget stops exits 2, as a mistake does, and only stopped_by tells.
    assert document(stopped)["exit"] == 2
    assert document(stopped)["stopped_by"] == "budget"
    assert document(stopped)["cost_usd"] == 0.0
    assert "stopped by: budget" in texts(stopped)[0]
    assert guard(stopped)["session_spent_usd"] == 0.004
    assert crashed.is_error and crashed.structured_content is None
    assert guard(crashed)["session_spent_usd"] == 0.008


async def test_a_second_spend_while_one_runs_is_refused(workspace: Workspace) -> None:
    workspace.write_config("slow:hang")
    async with (
        connect(workspace, "--allow-probe") as session,
        running_test(workspace, session),
    ):
        for tool, arguments in (
            ("test", {}),
            ("record", {}),
            ("init", {"probe": "acme.agent:answer"}),
        ):
            refused = await session.call_tool(tool, arguments)
            assert refused.is_error
            assert texts(refused) == [mcp_server.BUSY]
        # The tools that spend nothing still work.
        check = await session.call_tool("check", {})
        show = await session.call_tool("show", {})
    assert document(check)["status"] == "ok"
    assert document(show)["command"] == "show"


async def test_the_next_spend_waits_until_a_cancelled_one_has_stopped(workspace: Workspace) -> None:
    workspace.write_config("stubborn:ignore_sigterm")
    async with connect(workspace) as session:
        async with running_test(workspace, session, "ignoring-*"):
            pass
        refusals = 0
        while True:
            result = await session.call_tool("record", {"tests": ["nobody"]})
            if texts(result) != [mcp_server.BUSY]:
                break
            refusals += 1
            await anyio.sleep(0.05)
        processes = workspace.processes()
    assert refusals > 0
    assert document(result)["command"] == "record"
    assert len(processes) == 1, processes  # only the server


async def test_progress_arrives_until_the_servers_time_limit_stops_a_test(
    workspace: Workspace,
) -> None:
    workspace.write_config("slow:hang")
    messages: list[str | None] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        messages.append(message)

    async with connect(workspace, "--call-timeout", "8") as session:
        result = await session.call_tool("test", {}, progress_callback=on_progress)
        processes = workspace.processes()
    assert messages[0] == "test running for 5 s; cost cap $5"
    assert result.is_error
    assert document(result)["status"] == "infra"
    assert "stopped after the server's 8 s limit" in texts(result)[0]
    assert len(processes) == 1, processes  # only the server


async def test_a_cancelled_test_stops_and_leaves_no_process(workspace: Workspace) -> None:
    workspace.write_config("slow:hang")
    async with connect(workspace) as session:
        async with running_test(workspace, session):
            pass
        await wait_until(lambda: workspace.commands_run() == ["check", "test"])
        processes = workspace.processes()
    assert len(processes) == 1, processes  # only the server
    # The status shows that the command had time to print its document.
    assert "the call was cancelled" in workspace.command_log()[-1]
    assert workspace.command_log()[-1].endswith(", status infra")


async def test_a_command_that_ignores_sigterm_is_killed_with_all_it_started(
    workspace: Workspace,
) -> None:
    workspace.write_config("stubborn:leave_a_process")
    workspace.patch_commands("""
    import signal
    set_handler = signal.signal
    set_handler(signal.SIGTERM, signal.SIG_IGN)
    def set_other_handler(number, handler):
        if number != signal.SIGTERM:
            return set_handler(number, handler)
    signal.signal = set_other_handler
    """)
    async with connect(workspace) as session:
        async with running_test(workspace, session, "left-behind"):
            cancelled = time.monotonic()
        await wait_until(lambda: workspace.commands_run() == ["check", "test"])
        waited = time.monotonic() - cancelled
        await wait_until(lambda: len(workspace.processes()) == 1)  # only the server
    assert waited >= mcp_server.STOP_GRACE_S - 1
    assert "test: exit -9 " in workspace.command_log()[-1]
    assert ", 0 left over" not in workspace.command_log()[-1]


async def test_a_client_that_leaves_with_four_stubborn_runs_leaves_no_process(
    workspace: Workspace,
) -> None:
    workspace.write_config("stubborn:ignore_sigterm", "parallel = 4", runs=4)
    async with connect(workspace) as session, running_test(workspace, session, "ignoring-*"):
        await wait_until(lambda: len(list(workspace.root.glob("ignoring-*"))) == 4)
    await wait_until(lambda: workspace.processes() == {})


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
async def test_a_signal_to_the_server_stops_a_running_test(
    signum: signal.Signals, workspace: Workspace
) -> None:
    workspace.write_config("slow:hang")
    async with connect(workspace) as session, running_test(workspace, session):
        processes = workspace.processes()
        os.kill(next(pid for pid in processes if SERVER in processes[pid]), signum)
        await wait_until(lambda: workspace.processes() == {})
    assert workspace.command_log()[-1].endswith(", status infra")


async def test_an_error_inside_the_server_stops_a_running_test(workspace: Workspace) -> None:
    workspace.write_config("slow:hang")
    workspace.patch_server("""
    import pathlib
    import anyio
    from scrimmage import mcp_server
    supervise = mcp_server.Scrimmage.supervise
    async def fail():
        while not pathlib.Path("hanging").exists():
            await anyio.sleep(0.05)
        raise RuntimeError("an error in a server task")
    async def supervise_and_fail(self, child):
        if child.command == "test":
            self.group.start_soon(fail)
        await supervise(self, child)
    mcp_server.Scrimmage.supervise = supervise_and_fail
    """)
    with anyio.fail_after(120):
        async with connect(workspace) as session:
            with pytest.raises(MCPError, match="closed"):
                await session.call_tool("test", {})
            await wait_until(lambda: workspace.processes() == {})
    assert "scrimmage-mcp: stopped on an error" in workspace.log.read_text()
    assert workspace.command_log()[-1].endswith(", status infra")


async def test_a_cancel_while_a_command_starts_still_stops_it(
    workspace: Workspace, tmp_path: Path
) -> None:
    workspace.write_config("slow:hang")
    starting = tmp_path / "starting"
    workspace.patch_server(f"""
    import pathlib
    import anyio
    open_process = anyio.open_process
    async def open_slowly(*args, **kwargs):
        process = await open_process(*args, **kwargs)
        if args[0][4] == "test":
            pathlib.Path({str(starting)!r}).touch()
            await anyio.sleep(3)
        return process
    anyio.open_process = open_slowly
    """)
    async with connect(workspace) as session:
        async with anyio.create_task_group() as group:
            group.start_soon(session.call_tool, "test", {})
            await wait_until(starting.exists)
            group.cancel_scope.cancel()
        await wait_until(lambda: workspace.commands_run() == ["check", "test"])
        processes = workspace.processes()
    assert len(processes) == 1, processes  # only the server


async def test_a_shutdown_while_a_command_starts_still_stops_it(workspace: Workspace) -> None:
    workspace.write_config("slow:hang")
    workspace.patch_server("""
    import os, signal
    import anyio
    open_process = anyio.open_process
    async def open_during_shutdown(*args, **kwargs):
        process = await open_process(*args, **kwargs)
        if args[0][4] == "test":
            os.kill(os.getpid(), signal.SIGTERM)
            await anyio.sleep(1)
        return process
    anyio.open_process = open_during_shutdown
    """)
    with anyio.fail_after(120):
        async with connect(workspace) as session:
            with pytest.raises(MCPError, match="closed"):
                await session.call_tool("test", {})
            await wait_until(lambda: workspace.processes() == {})
    assert "the call was cancelled" in workspace.command_log()[-1]
