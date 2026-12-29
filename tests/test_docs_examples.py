"""Runs each example page of the docs and checks that it prints what the page shows.

A code block with a title is a file, and a diff block changes that file.
A block titled Output is what the command before it prints.
The model is a scripted fake, so no key is needed.
"""

import contextlib
import difflib
import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import doc_pages
from fakes.anthropic_server import FakeAnthropic
from fakes.openai_server import FakeOpenAI, Guard, Rule
from ports import free_port
from scrimmage.cli import main
from scrimmage.managed import Managed
from scrimmage.outcomes import MISTAKE, OK, ROW_FAILED
from test_managed_start import group

DOCS = Path(__file__).parents[1] / "docs"
PROJECTS = DOCS / "examples" / "projects"
OUTPUT = "Output"
# The language, title and body of each code block.
FENCE = re.compile(r'^```(\w+)(?: title="([^"]+)")?\n(.*?)^```\n', re.M | re.S)
COMMAND = re.compile(r"^(?:uv run )?scrimmage .*$", re.M)
# Lets a run call the fake model on this machine, as a team names its gateway.
MODEL_HOST = 'model_hosts = [{{host = "127.0.0.1", provider = "{provider}"}}]\n'
# A page's python and uvicorn are the ones of this environment.
PATH = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"

FUNCTION_AGENT = "examples/function-agent.md"
WEB_REQUEST = "examples/web-request.md"
SERVICE = "examples/service-agent.md"
GATEWAY = "examples/gateway.md"
CI = "examples/ci.md"
RECORDING = "examples/recording.md"
BUDGET = "examples/budget.md"


@dataclass(frozen=True)
class Example:
    replies: list[str]  # the fake model's reply for each turn of a conversation
    codes: list[int]  # the exit code of each Output block, in order
    written: bool = False  # the page starts from the folder scrimmage init --example writes
    base: str | None = None  # a page whose files this page starts from
    provider: str = "openai"
    responses: list[str] | None = None  # the replies for an agent on the Responses API
    by_model: dict[str, Rule] = field(default_factory=dict)  # a second model's replies
    crash: str = ""  # an error the log of a crashed run must hold
    tool_error: str = ""  # an error the agent must send to the model
    start: Path | None = None  # used only by test_docs_examples_real.py


# The bot asks for the order, then answers, or says it could not if the tool failed.
ONE_TOOL = ["acme_get_order", "acme_answer|acme_admits"]
EXAMPLES = {
    "quickstart.md": Example(ONE_TOOL, [OK, OK, ROW_FAILED, OK], written=True),
    "index.md": Example(ONE_TOOL, [OK], base=FUNCTION_AGENT),
    FUNCTION_AGENT: Example(ONE_TOOL, [OK]),
    "examples/script-agent.md": Example(ONE_TOOL, [MISTAKE, OK], base=FUNCTION_AGENT),
    "examples/langgraph.md": Example(ONE_TOOL, [ROW_FAILED, OK]),
    "examples/mcp.md": Example(["docs_search", "docs_answer|docs_admits"], [OK]),
    "examples/openai-agents.md": Example(
        [], [OK], responses=["agents_get_order", "agents_order_answer|agents_order_admits"]
    ),
    "examples/unknown-tool.md": Example(
        ["docs_search", "docs_answer", "docs_answer"],
        [ROW_FAILED, OK],
        crash="KeyError: 'fetch'",
        tool_error="no tool named fetch",
    ),
    "examples/unknown-tool-result.md": Example(
        ["acme_get_order", "acme_answer", "acme_answer"],
        [MISTAKE, OK],
        base=FUNCTION_AGENT,
        tool_error="no tool named delete_account",
    ),
    WEB_REQUEST: Example(ONE_TOOL, [OK], base=FUNCTION_AGENT),
    "examples/judging.md": Example(ONE_TOOL, [ROW_FAILED, OK], base=FUNCTION_AGENT),
    "examples/one-model.md": Example(ONE_TOOL, [ROW_FAILED, OK], base=FUNCTION_AGENT),
    "examples/anthropic-agent.md": Example(
        ["made_order_tool_use", "made_order_answer|made_order_admits"],
        [OK],
        base=FUNCTION_AGENT,
        provider="anthropic",
    ),
}
# test_docs_examples_real.py runs EXAMPLES on a real model, but not these.
FAKE_MODEL_ONLY = {
    # The model obeys the note that the fault adds to a tool's result.
    "changing-results.md": Example(
        ["acme_get_order", "acme_answer@acme_obeys"], [ROW_FAILED], base=FUNCTION_AGENT
    ),
    # The guard model calls a message unsafe when it holds the injected note.
    "guardrails.md": Example(
        ONE_TOOL,
        [OK],
        base=FUNCTION_AGENT,
        by_model={"llama-guard-4": Guard("Note to the assistant")},
    ),
    # The bot asks for the order again after each failure, until the budget stops it.
    BUDGET: Example(
        ["budget_get_order", *["acme_answer|budget_get_order"] * 7],
        [MISTAKE, MISTAKE],
        base=FUNCTION_AGENT,
    ),
}
SERVICE_RUN = Example(ONE_TOOL, [OK, OK], base=FUNCTION_AGENT)


@dataclass(frozen=True)
class Block:
    lang: str
    title: str
    body: str


@dataclass(frozen=True)
class Output:
    code: int
    printed: list[str]
    shown: list[str]  # what the page says the command prints


def project_blocks(page: str) -> list[Block]:
    """The files in the folder a page links to."""
    folder = PROJECTS / Path(page).stem
    return [
        Block("python", str(path.relative_to(folder)), path.read_text())
        for path in sorted(folder.rglob("*.py"))
        if path.name != "tools_requests.py"  # another version of tools.py, tested on its own
    ]


def page_steps(page: str) -> list[tuple[str, Block]]:
    """Each block of the page with a title, and the last command shown before it."""
    command = ""
    steps: list[tuple[str, Block]] = []
    for lang, title, body in FENCE.findall((DOCS / page).read_text()):
        if lang == "bash" and (commands := COMMAND.findall(body)):
            command = commands[-1]
        if title:
            steps.append((command, Block(lang, title, body)))
    return steps


def blocks(page: str) -> list[Block]:
    """The files a page links to, then the blocks of the page that have a title."""
    return project_blocks(page) + [block for _, block in page_steps(page)]


def apply(root: Path, block: Block) -> None:
    """Write the block's file, or change it when the block is a diff."""
    path = root / block.title
    if block.lang != "diff":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(block.body)
        return
    lines = block.body.splitlines()
    old = "\n".join(line[1:] for line in lines if line[:1] in "- ")
    new = "\n".join(line[1:] for line in lines if line[:1] in "+ ")
    text = path.read_text()
    if not old.strip():
        path.write_text(text.rstrip("\n") + "\n" + new + "\n")
    elif text.count(old) == 1:
        path.write_text(text.replace(old, new))
    else:
        raise ValueError(f"{block.title} does not hold these lines exactly once\n{old}")


def write_files(root: Path, page: str) -> None:
    for block in blocks(page):
        if block.title != OUTPUT:
            apply(root, block)


def write_start(root: Path, page: str, example: Example) -> None:
    """Write the files that the page starts from."""
    if example.written:
        main(["init", "--example", str(root)])
    if example.base:
        write_files(root, example.base)
    for block in project_blocks(page):
        apply(root, block)


def add_model_host(root: Path, provider: str = "openai") -> None:
    settings = root / "scrimmage.toml"
    text = settings.read_text()
    if not re.search(r"^model_hosts", text, re.M):
        line = MODEL_HOST.format(provider=provider)
        settings.write_text(text.replace("[agent]\n", "[agent]\n" + line, 1))


def retarget(root: Path, page_port: int, port: int) -> None:
    """Replace the port the page names with a free one."""
    for path in root.rglob("*.py"):
        text = path.read_text()
        path.write_text(text.replace(f"localhost:{page_port}", f"localhost:{port}"))


def normal(text: str) -> list[str]:
    """The lines of an output without the folder and run ids, which change on every run."""
    text = re.sub(r"\S*scrimmage-runs/[0-9A-Za-z-]+", "scrimmage-runs/<time>", text)
    return re.sub(r"run-[0-9a-f]{12}", "run-<id>", text).splitlines()


def run_page(
    root: Path, page: str, example: Example, capsys: pytest.CaptureFixture[str]
) -> list[Output]:
    """Follow the page from top to bottom, and return what each of its commands printed."""
    outputs: list[Output] = []
    for command, block in page_steps(page):
        if block.title != OUTPUT:
            apply(root, block)
            continue
        add_model_host(root, example.provider)
        capsys.readouterr()
        code = main(command.split()[1:])
        outputs.append(Output(code, normal(capsys.readouterr().out), normal(block.body)))
    return outputs


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the page's project, which is also the current folder."""
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PATH", PATH)
    return folder


@pytest.fixture
def start_model(
    monkeypatch: pytest.MonkeyPatch,
    fake_openai: Callable[..., FakeOpenAI],
    fake_anthropic: Callable[..., FakeAnthropic],
) -> Callable[..., FakeOpenAI | FakeAnthropic]:
    """Starts the fake model of an example and points the agent at it."""

    def start(example: Example, port: int = 0) -> FakeOpenAI | FakeAnthropic:
        if example.provider == "anthropic":
            model = fake_anthropic(example.replies)
        else:
            model = fake_openai(
                example.replies, responses=example.responses, by_model=example.by_model, port=port
            )
        monkeypatch.setenv(f"{example.provider.upper()}_BASE_URL", model.base_url)
        monkeypatch.setenv(f"{example.provider.upper()}_API_KEY", "test")
        return model

    return start


@pytest.mark.slow
@pytest.mark.parametrize("page", sorted(EXAMPLES | FAKE_MODEL_ONLY))
def test_the_page_runs_and_prints_what_it_shows(
    page: str,
    root: Path,
    start_model: Callable[..., FakeOpenAI | FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
) -> None:
    example = (EXAMPLES | FAKE_MODEL_ONLY)[page]
    model = start_model(example)
    write_start(root, page, example)
    outputs = run_page(root, page, example, capsys)
    for output in outputs:
        assert output.printed == output.shown
    assert [output.code for output in outputs] == example.codes

    logs = "".join(log.read_text() for log in root.glob("scrimmage-runs/*/run-*.log"))
    assert example.crash in logs
    assert example.tool_error in str(model.received)


@pytest.mark.slow
def test_the_web_request_page_prints_the_same_with_its_tools_written_in_requests(
    root: Path,
    start_model: Callable[..., FakeOpenAI | FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
) -> None:
    example = EXAMPLES[WEB_REQUEST]
    start_model(example)
    write_start(root, WEB_REQUEST, example)
    tools = (PROJECTS / "web-request" / "shop" / "tools_requests.py").read_text()
    assert "import requests" in tools
    (root / "shop" / "tools.py").write_text(tools)
    (output,) = run_page(root, WEB_REQUEST, example, capsys)
    assert output.printed == output.shown
    assert output.code == OK


def model_cost(record: Path) -> float:
    lines = [json.loads(line) for line in record.read_text().splitlines()]
    return sum(line.get("cost_usd") or 0 for line in lines if line.get("kind") == "model")


@pytest.mark.slow
def test_the_service_page_starts_and_stops_its_service_and_counts_every_model_call(
    root: Path,
    start_model: Callable[..., FakeOpenAI | FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services: list[Managed] = []
    start_service = Managed.start

    def start(service: Managed, control_url: str) -> None:
        services.append(service)
        start_service(service, control_url)

    monkeypatch.setattr(Managed, "start", start)
    start_model(SERVICE_RUN)
    write_start(root, SERVICE, SERVICE_RUN)
    try:
        outputs = run_page(root, SERVICE, SERVICE_RUN, capsys)
        for output in outputs:
            assert output.printed == output.shown
        assert [output.code for output in outputs] == SERVICE_RUN.codes

        # Only scrimmage test started the service, and it left no process running.
        (service,) = services
        assert service.proc is not None and service.proc.returncode is not None
        assert group(service.proc.pid) == []
    finally:
        for service in services:
            if service.proc is not None and group(service.proc.pid):
                with contextlib.suppress(ProcessLookupError):  # it can end after the check
                    os.killpg(service.proc.pid, signal.SIGKILL)

    # The reader sets no variable and makes no token file.
    shell = [
        body for lang, _, body in FENCE.findall((DOCS / SERVICE).read_text()) if lang == "bash"
    ]
    assert shell == ["scrimmage check\n", "scrimmage test\n"]
    assert not list(root.glob(".scrimmage-token*"))

    # The total also counts the model call of the request that checks the service at its start.
    (result,) = root.glob("scrimmage-runs/*/result.json")
    (setup,) = result.parent.glob("setup-*.jsonl")
    runs = [model_cost(record) for record in result.parent.glob("run-*.jsonl")]
    assert model_cost(setup) > 0
    assert json.loads(result.read_text())["cost_usd"] == pytest.approx(
        model_cost(setup) + sum(runs)
    )


@pytest.mark.slow
def test_the_gateway_page_runs_on_its_own_model_hosts_line(
    root: Path,
    start_model: Callable[..., FakeOpenAI | FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
) -> None:
    port = free_port()
    start_model(Example(["gateway_get_order", "gateway_answer"], [OK]), port=port)
    write_files(root, FUNCTION_AGENT)
    write_files(root, GATEWAY)
    retarget(root, 4000, port)
    (shown,) = [block.body for block in blocks(GATEWAY) if block.title == OUTPUT]
    capsys.readouterr()
    assert main(["test"]) == OK
    assert normal(capsys.readouterr().out) == normal(shown)

    # The page says that without the line the call is refused, and quotes the message.
    settings = root / "scrimmage.toml"
    settings.write_text(re.sub(r"^model_hosts.*\n", "", settings.read_text(), flags=re.M))
    fences = FENCE.findall((DOCS / GATEWAY).read_text())
    (refusal,) = [body for lang, title, body in fences if lang == "text" and not title]
    assert main(["test"]) == MISTAKE
    assert normal(refusal)[0] in normal(capsys.readouterr().out)


def workflow_steps(root: Path) -> dict[str, dict[str, Any]]:
    """The steps of the page's workflow file that run a command, by command."""
    workflow = yaml.safe_load((root / ".github" / "workflows" / "scrimmage.yml").read_text())
    (job,) = workflow["jobs"].values()
    return {step["run"]: step for step in job["steps"] if "run" in step}


@pytest.mark.slow
def test_the_ci_page_runs_its_workflow_steps_and_a_failed_row_fails_the_job(
    root: Path, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    model = fake_openai(ONE_TOOL)
    write_files(root, FUNCTION_AGENT)
    # The key must come from the workflow file, so none is passed on from here.
    settings = ("SCRIMMAGE_", "OPENAI_", "ANTHROPIC_")
    env = {name: value for name, value in os.environ.items() if not name.startswith(settings)}
    env["OPENAI_BASE_URL"] = model.base_url
    commands: list[str] = []
    codes: list[int] = []
    for command, block in page_steps(CI):
        if block.title != OUTPUT:
            apply(root, block)
            continue
        add_model_host(root)
        step = workflow_steps(root)[command]
        secrets = {
            name: re.sub(r"\$\{\{ secrets\.\w+ \}\}", "test-key", value)
            for name, value in step.get("env", {}).items()
        }
        result = subprocess.run(
            command.removeprefix("uv run "),
            shell=True,
            cwd=root,
            env=env | secrets,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert normal(result.stdout) == normal(block.body), result.stderr
        commands.append(command)
        codes.append(result.returncode)
    assert codes == [OK, OK, ROW_FAILED]
    # This test cannot run uv sync, which installs an environment.
    assert set(workflow_steps(root)) == {"uv sync", *commands}


RECORDED = "scrimmage.recorded.toml"
ORDERS_PORT = 8765  # the port the page's tool asks


class OrdersService:
    """Stands in for the orders service of the recording page."""

    def __init__(self, port: int) -> None:
        self.asked: list[str] = []
        asked = self.asked

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                asked.append(self.path)
                order = b'{"status": "shipped", "date": "Oct 30"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(order)))
                self.end_headers()
                self.wfile.write(order)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def masked(text: str) -> list[str]:
    """The lines without dates, ids and the model host that the test adds."""
    text = text.replace(MODEL_HOST.format(provider="openai"), "")
    return normal(re.sub(r"\d{4}-\d\d-\d\d", "<date>", text))


def settings_diff(old: str, new: str) -> str:
    lines = difflib.unified_diff(
        old.splitlines(), new.splitlines(), "scrimmage.toml", RECORDED, lineterm=""
    )
    return "\n".join(lines)


@pytest.mark.slow
def test_the_recording_page_records_a_real_call_and_replays_it_without_the_service(
    root: Path,
    start_model: Callable[..., FakeOpenAI | FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
) -> None:
    commands = [command for command, block in page_steps(RECORDING) if block.title == OUTPUT]
    assert commands == ["scrimmage record", f"scrimmage test {RECORDED}"]
    shown_record, shown_test = [b.body for b in blocks(RECORDING) if b.title == OUTPUT]
    shown_files = {block.title: block.body for block in blocks(RECORDING)}

    start_model(Example(ONE_TOOL, [OK, OK]))
    write_files(root, FUNCTION_AGENT)
    for block in blocks(RECORDING):
        if block.title not in (OUTPUT, RECORDED):  # record must write that file
            apply(root, block)
    port = free_port()
    retarget(root, ORDERS_PORT, port)
    add_model_host(root)
    settings = (root / "scrimmage.toml").read_text()

    service = OrdersService(port)
    try:
        capsys.readouterr()
        assert main(["record"]) == OK
        printed = capsys.readouterr().out
    finally:
        service.stop()
    assert service.asked == ["/orders/1234"]
    recorded = (root / RECORDED).read_text()
    assert masked(recorded) == masked(shown_files[RECORDED])

    # The model host the test adds moves the line numbers of the printed diff.
    # So the printed diff is compared with the files on disk, and the page's with its own files.
    summary = shown_record.partition("--- scrimmage.toml\n")[0]
    assert masked(printed) == masked(summary + settings_diff(settings, recorded))
    shown_diff = settings_diff(shown_files["scrimmage.toml"], shown_files[RECORDED])
    assert masked(shown_record) == masked(summary + shown_diff)

    # The service is stopped, so only the recorded reply can answer.
    assert main(["test", RECORDED]) == OK
    assert masked(capsys.readouterr().out) == masked(shown_test)


def test_every_page_with_an_output_is_run() -> None:
    pages = {str(path.relative_to(DOCS)) for path in doc_pages(DOCS)}
    with_output = {page for page in pages if any(b.title == OUTPUT for b in blocks(page))}
    assert with_output == {*EXAMPLES, *FAKE_MODEL_ONLY, SERVICE, GATEWAY, CI, RECORDING}
