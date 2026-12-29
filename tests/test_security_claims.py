"""What the security page promises about connections, processes, records and secrets."""

import asyncio
import contextlib
import re
import stat
import subprocess
import sys
import threading
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
import mcp
import mcp.client.session as mcp_session
import pytest
from mcp.server.mcpserver import MCPServer

from conftest import ACME, EXAMPLE, Project
from fakes.openai_server import FakeOpenAI
from scrimmage import config, http_gate, mcp_gate, protocol, state, tool_gate
from scrimmage.config import Fault, ModelHost
from scrimmage.control import ControlServer
from scrimmage.errors import ConfigError
from scrimmage.plan import Plan
from scrimmage.records import RecordStore
from scrimmage.redact import REMOVED, redact
from test_connection_faults import never_stopped
from test_http_gate import Budget, Sink
from test_stdlib_only import imported_roots

ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "packages" / "scrimmage" / "src" / "scrimmage"
SOURCE_FILES = sorted((ROOT / "packages").rglob("*.py"))

# Every standard library name that opens a connection or listens for one.
NETWORK = re.compile(
    r"\b(HTTPS?Connection|urlopen|build_opener|urlretrieve|create_connection|open_connection|"
    r"open_unix_connection|create_server|start_server|SMTP(?:_SSL)?|FTP(?:_TLS)?|"
    r"ServerProxy|ThreadingHTTPServer|HTTPServer|TCPServer|UDPServer|wrap_socket|"
    r"socket(?=\())\b"
)
# Every standard library way to start a process, and the modules that hold them.
PROCESS_STARTS = re.compile(
    r"\b(?:subprocess\.\w+\s*\(|Popen\s*\(|os\.(?:exec\w*|spawn\w*|system|popen|posix_spawnp?|"
    r"fork\w*)\s*\(|pty\.spawn\s*\(|ProcessPoolExecutor|multiprocessing\.\w+|"
    r"create_subprocess_\w+|open_process\s*\(|run_process\s*\(|resource_tracker\.ensure_running\s*\()"
)
PROCESS_MODULES = {"subprocess", "pty", "multiprocessing", "concurrent", "asyncio"}


def find_in_source(pattern: re.Pattern[str]) -> dict[str, set[str]]:
    """What the pattern finds in each source file, by file name."""
    found: dict[str, set[str]] = {}
    for path in SOURCE_FILES:
        for text in pattern.findall(path.read_text()):
            found.setdefault(path.name, set()).add(text)
    return found


def test_the_only_connections_are_to_the_control_server_and_the_service() -> None:
    """Reads the source. test_security_audit.py watches a real run for the same promise."""
    assert find_in_source(NETWORK) == {
        # The control server, and the client that talks to it from the agent.
        "control.py": {"ThreadingHTTPServer", "wrap_socket"},
        "client.py": {"HTTPConnection", "HTTPSConnection"},
        # The request to a team's service, at the address its file names.
        "service_client.py": {"HTTPConnection"},
        # The download of prices, only when a person runs scrimmage prices update.
        "prices_update.py": {"build_opener", "HTTPSConnection"},
        # Picks a free local port for a service, then closes it.
        "managed.py": {"socket"},
        # These wrap the agent's own connections and open none.
        "ungated.py": {"HTTPConnection"},
        "urllib3_gate.py": {"HTTPConnection"},
        "http_client_gate.py": {"HTTPConnection", "HTTPSConnection"},
    }
    socket_names = set[str]().union(*find_in_source(re.compile(r"\bsocket\.(\w+)")).values())
    # None of these connects. Only managed.py makes a socket, for the free port above.
    assert socket_names == {
        "gethostname",
        "SHUT_RDWR",
        "socket",
        "gaierror",
        "EAI_NONAME",
        "getdefaulttimeout",
    }


def test_only_the_prices_update_command_calls_the_one_fetch() -> None:
    uses = [
        (path.name, use)
        for path in SOURCE_FILES
        if path.name != "prices_update.py"
        for use in re.findall(r"^.*\bprices_update\b[.\w]*", path.read_text(), re.M)
    ]
    # The import is indented, so it runs only inside the prices command.
    assert uses == [
        ("cli.py", "        from scrimmage import prices_update"),
        ("cli.py", "        return prices_update.update"),
    ]


@pytest.mark.slow
def test_loading_the_command_and_a_test_runs_modules_never_loads_the_fetch() -> None:
    code = (
        "import sys\n"
        "from scrimmage import bootstrap, cli, config, control, http_gate, plan, runner\n"
        "assert cli.main(['check', sys.argv[1]]) == 0\n"
        "print('scrimmage.prices_update' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, EXAMPLE / "scrimmage.toml"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "False"


def test_the_only_processes_scrimmage_starts_are_its_runs() -> None:
    """Start-up inside the agent runs before anything could watch it, so this reads the source."""
    assert find_in_source(PROCESS_STARTS) == {
        # These start the agent, the test copy of a service, and the MCP server's commands.
        "runner.py": {"subprocess.Popen("},
        "run_command.py": {"os.execvpe("},
        "managed.py": {"subprocess.Popen("},
        "mcp_server.py": {"open_process("},
        # Starts Python's resource tracker once in a service, and names the rest to refuse them.
        "process_gate.py": {
            "resource_tracker.ensure_running(",
            "ProcessPoolExecutor",
            "multiprocessing.connection",
            "multiprocessing.pool",
            "multiprocessing.process",
            "multiprocessing.queues",
            "multiprocessing.util",
        },
        # These only name a module of Python's and start nothing.
        "threadctx.py": {"multiprocessing.pool"},
        "bootstrap.py": {"multiprocessing.resource_tracker", "multiprocessing.forkserver"},
    }
    # Reads the imports too, so __import__("subprocess") is found.
    imports = {path.name: imported_roots(path) & PROCESS_MODULES for path in SOURCE_FILES}
    assert {name: modules for name, modules in imports.items() if modules} == {
        "runner.py": {"subprocess", "concurrent"},
        "managed.py": {"subprocess"},
        "mcp_server.py": {"subprocess", "asyncio"},
        "process_gate.py": {"multiprocessing"},
        # These use only threads and event loops.
        "executor.py": {"concurrent"},
        "http_gate.py": {"asyncio"},
        "mcp_gate.py": {"asyncio"},
        "asgi_gate.py": {"asyncio"},
        "start.py": {"asyncio"},
        "threadctx.py": {"asyncio"},
    }


def test_the_control_server_listens_on_loopback_only(tmp_path: Path) -> None:
    control = ControlServer("f00d" * 16, RecordStore(tmp_path / "records"))
    control.server.server_close()
    assert control.server.server_address[0] == "127.0.0.1"
    assert control.url.startswith("http://127.0.0.1:")


@pytest.mark.slow
def test_the_record_root_is_owner_only_even_if_it_was_open(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    records = project.root / "scrimmage-runs"
    records.mkdir()
    records.chmod(0o755)
    assert project.test(fake_openai(ACME)).finished
    assert stat.S_IMODE(records.stat().st_mode) == 0o700


LETTERS = "abcdefghijklmnopqrstuvwxyz"
# Each secret the page lists, in two parts so that no secret scanner takes it for a real one.
SECRETS = [
    ("sk-", LETTERS),
    ("sk-proj-", LETTERS),
    ("sk-ant-", LETTERS),
    ("sk-svcacct-", LETTERS),
    ("AKIA", "Q" * 16),
    ("ASIA", "Q" * 16),
    ("AIza", "B" * 35),
    ("ghp_", "a1B2" * 9),
    ("gho_", "a1B2" * 9),
    ("ghu_", "a1B2" * 9),
    ("ghs_", "a1B2" * 9),
    ("ghr_", "a1B2" * 9),
    ("github_pat_", LETTERS),
    ("xoxa-", LETTERS),
    ("xoxb-", LETTERS),
    ("xoxe-", LETTERS),
    ("xoxp-", LETTERS),
    ("xoxr-", LETTERS),
    ("xoxs-", LETTERS),
    ("xoxe.xoxp-", LETTERS),
    ("xapp-", LETTERS),
    ("Bearer ", LETTERS),
    ("Authorization: Basic ", "dXNlcjpwYXNz"),
    ("password=", "hunter2"),
    ("password%3D", "hunter2"),
    ("password=", "'hunter2'"),
    ("passwd=", "hunter2"),
    ("token=", "hunter2"),
    ("token=", "<hunter2>"),
    ("access_token=", "hunter2"),
    ("secret=", "hunter2"),
    ("secret=", '"hunter 2"'),
    ("client_secret=", "hunter2"),
    ("api_key=", "hunter2"),
    ("DB_PASSWORD=", "hunter2"),
    ("AWS_SECRET_ACCESS_KEY=", "abc123"),
    ("GITHUB_TOKEN=", "x1"),
    ("MY_API_KEY=", "k1"),
    ("eyJ", f"{LETTERS}.ey{LETTERS}.{LETTERS}"),
]


@pytest.mark.parametrize(("start", "rest"), SECRETS)
def test_each_listed_secret_shape_is_removed(start: str, rest: str) -> None:
    assert redact(f"value: {start}{rest} end") == f"value: {REMOVED} end"


@pytest.mark.parametrize("text", ["pw is hunter2", "pass=hunter2", "password: hunter2"])
def test_a_secret_with_no_known_shape_passes_through_redaction(text: str) -> None:
    """A limit the page states."""
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "next_page_token=abc",
        "page_token=abc",
        "is_secret=true",
        "has_token=1",
        "top_secret=false",
        "max_token=100",
        "min_token=1",
        "num_token=3",
        "n_token=3",
        "eos_token=2",
        "bos_token=1",
        "pad_token=0",
        "unk_token=3",
        "sep_token=4",
        "cls_token=5",
        "mytoken=5",
    ],
)
def test_names_that_are_not_credentials_are_kept(text: str) -> None:
    assert redact(text) == text


def test_the_numbers_on_the_security_page_are_the_codes() -> None:
    page = (ROOT / "docs" / "security.md").read_text()
    control = (SOURCE / "control.py").read_text()
    records = (SOURCE / "records.py").read_text()
    runner = (SOURCE / "runner.py").read_text()
    assert '("127.0.0.1", 0)' in control and "`127.0.0.1`" in page
    assert "mode=0o700" in records and "0o700" in runner and "`0700`" in page
    assert "0o600" in records and "`0600`" in page
    assert protocol.WINDOW_S == 60 and "more than 60 seconds" in page
    assert "self.token = secrets.token_hex(32)" in runner and "256 bits" in page
    assert config.DEFAULT_BUDGET_USD == 5 and "$5 unless" in page
    assert "hashlib.sha256" in (SOURCE / "protocol.py").read_text() and "HMAC-SHA256" in page


class CountingServer(ThreadingHTTPServer):
    """A local server that keeps every request it gets."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                requests.append(f"{self.command} {self.path}")
                self.rfile.read(int(self.headers.get("content-length") or 0))
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = answer

            def log_message(self, format: str, *args: object) -> None:
                pass

        super().__init__(("127.0.0.1", 0), Handler)


@pytest.fixture
def server() -> Iterator[CountingServer]:
    server = CountingServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def start_run(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Sink]]:
    """Starts a run in this process and returns what its gates record."""
    # Puts the MCP library's own method back after the test.
    monkeypatch.setattr(
        mcp_session.ClientSession, "send_request", mcp_session.ClientSession.send_request
    )

    def start(fault: Fault, real: tuple[str, ...] = ()) -> Sink:
        sink = Sink()
        hosts = (ModelHost("localhost", "openai"),)
        tools = ("shop.tools:lookup",)
        plan = Plan("run-1", "t", "row", (), (fault,), tools, real, 60.0, model_hosts=hosts)
        run = state.RunState(plan, sink, [])
        http_gate.patch(httpx2, http_gate.Context(run, Budget(), sink, never_stopped))
        mcp_gate.patch(mcp_session, mcp_gate.Gate(run, sink, never_stopped))
        state.install(run)
        return sink

    yield start
    state.install(None)


def call_model(port: int) -> None:
    # Offers a tool, which the unknown tool fault needs.
    tool = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}
    messages = [{"role": "user", "content": "hi"}]
    request = {"model": "gpt-4o-mini", "messages": messages, "tools": [tool]}
    httpx2.Client().post(f"http://localhost:{port}/v1/chat/completions", json=request)


def call_web(port: int) -> None:
    httpx2.Client().get(f"http://127.0.0.1:{port}/stock/SKU-42")


def call_tool(port: int) -> None:
    def lookup() -> str:
        # No gate watches urllib here, so the server sees the tool run.
        urllib.request.urlopen(f"http://127.0.0.1:{port}/tool", timeout=5).close()
        return "shipped"

    tool_gate.gate(lookup, "lookup")()


def call_mcp(port: int) -> None:
    docs = MCPServer("docs")

    @docs.tool()
    def search() -> str:  # pyright: ignore[reportUnusedFunction]
        urllib.request.urlopen(f"http://127.0.0.1:{port}/mcp", timeout=5).close()
        return "shipped"

    async def call() -> None:
        async with mcp.Client(docs) as client:
            await client.call_tool("search", {})

    asyncio.run(call())


# For each kind of call, the name a fault gives it and the code that makes it.
CALLS: dict[str, tuple[str, Callable[[int], None]]] = {
    "model": ("model", call_model),
    "http": ("http:127.0.0.1", call_web),
    "tool": ("tool:lookup", call_tool),
    "mcp": ("mcp:docs/search", call_mcp),
}


def read_fault(word: str, kind: str) -> Fault | None:
    """The fault as scrimmage.toml gives it, or None if the word does not work on this kind."""
    label, _ = CALLS[kind]
    do = "status 503" if word == "status" else word
    table: dict[str, object] = {"call": label, "do": do, "when": "first 1"}
    if kind == "model":
        table["model"] = "gpt-4o-mini"
    try:
        return config.fault_from(config.checked("fault", table, "the fault"), "t")
    except ConfigError:
        return None


# Read from the product, so a fault added later is tested too.
FAULTS_THAT_SEND_NOTHING = [
    pytest.param(kind, fault, id=f"{word} {kind}")
    for word in config.FAULTS
    if word not in config.CARRIED
    for kind in CALLS
    if (fault := read_fault(word, kind))
]


@pytest.mark.parametrize(("kind", "fault"), FAULTS_THAT_SEND_NOTHING)
def test_no_fault_but_the_carried_ones_sends_a_request(
    start_run: Callable[..., Sink], server: CountingServer, kind: str, fault: Fault
) -> None:
    sink = start_run(fault)
    _, make_call = CALLS[kind]
    with contextlib.suppress(Exception):  # many faults raise an error in the agent
        make_call(server.server_port)
    assert server.requests == []
    assert [line["action"] for line in sink.lines if line.get("kind") == kind] == ["fault"]


def test_every_kind_of_call_is_tested_with_the_faults_that_work_on_it() -> None:
    tested = {str(case.id) for case in FAULTS_THAT_SEND_NOTHING}
    assert tested >= {"refused http", "dns model", "timeout mcp", "error tool"}
    # These two replace the model's whole reply, so they send nothing.
    assert tested >= {"refuse model", "unknown tool model"}
    assert tested.isdisjoint({"refused tool", "append http"})


@pytest.mark.parametrize("kind", CALLS)
def test_a_call_that_is_let_through_reaches_the_server_once(
    start_run: Callable[..., Sink], server: CountingServer, kind: str
) -> None:
    """Proves that the server of the tests above would see a request of each kind."""
    label, make_call = CALLS[kind]
    if kind == "model":
        start_run(Fault(label, "slow 0.01s", "always"))
    else:
        start_run(Fault(label, "append", "always", text=" more"), real=(label,))
    make_call(server.server_port)
    assert len(server.requests) == 1
