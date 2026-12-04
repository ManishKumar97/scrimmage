"""Every example in the docs runs, and prints what its page shows.

A page's code blocks with a title are its files: `title="shop/agent.py"` writes that file,
and a `diff` block changes the file it names. A block titled "Output" is what
the command in the block before it prints, `scrimmage test` or `scrimmage check`, so each
one runs that command and compares, line by line.
The model is the fake OpenAI server, scripted per page below, so no key is needed.
"""

import contextlib
import difflib
import json
import os
import re
import shutil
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
from fakes.openai_server import FakeOpenAI, Guard, Reply, Rule, text_of, tool_failed
from ports import free_port
from scrimmage.cli import main
from scrimmage.managed import Managed
from scrimmage.outcomes import MISTAKE, OK, ROW_FAILED
from test_managed_start import group

DOCS = Path(__file__).parents[1] / "docs"
OUTPUT = "Output"
FENCE = re.compile(r'^```(\w+)(?: title="([^"]+)")?\n(.*?)^```\n', re.M | re.S)
# The fake model server listens on 127.0.0.1, which a team would name as its gateway.
FAKE_HOST = 'model_hosts = [{{host = "127.0.0.1", provider = "{provider}"}}]\n'


@dataclass(frozen=True)
class Example:
    replies: list[str]  # the fake model's reply for each turn of a conversation
    codes: list[int]  # the exit code of each Output block, in order
    start: Path | None = None  # a folder the page starts from, or none
    written: bool = False  # the page starts from the folder `scrimmage init --example` writes
    base: str | None = None  # a page whose files this page starts from
    by_model: dict[str, Rule] | None = None  # models answered by what they are sent
    logs: dict[int, str] | None = None  # an Output's number -> text one of its run logs holds
    provider: str = "openai"  # the API the agent speaks, so the fake server that answers it
    own_host: bool = False  # the page names its model host itself, so the test adds no line
    port: int = 0  # the port the page's address names, which a run copy moves to a free one
    responses: list[str] | None = None  # the fake's reply for each turn of a Responses agent


@dataclass(frozen=True)
class ByTools:
    """A main model that follows the script of the tool its request offers.

    A script lists the reply for each turn, `a|b` as in the fake server's replies. A page
    with two agents on one model name gives each agent its own script this way: a request
    that offers the tool of exactly one script gets that script, and any other request gets
    no reply, which the fake records as an error. `needs` maps a script's tool and a turn
    to a text some tool message of the request must hold, or that turn gets no reply.
    `unused` names the script entries no request asked for."""

    scripts: dict[str, tuple[str, ...]]
    needs: dict[tuple[str, int], str] = field(default_factory=dict)
    used: set[tuple[str, int]] = field(default_factory=set)

    def __post_init__(self) -> None:
        for turns in self.scripts.values():
            for name in turns:
                Reply(name)  # a missing fixture fails before the test runs

    @property
    def unused(self) -> list[tuple[str, int]]:
        every = {(tool, turn) for tool, turns in self.scripts.items() for turn in range(len(turns))}
        return sorted(every - self.used)

    def __call__(self, request: dict[str, Any]) -> Reply | None:
        offered = {str(t.get("function", {}).get("name")) for t in request.get("tools", [])}
        matching = [tool for tool in self.scripts if tool in offered]
        messages = request.get("messages", [])
        turn = sum(1 for m in messages if m.get("role") == "assistant")
        if len(matching) != 1 or turn >= len(self.scripts[matching[0]]):
            return None
        tool = matching[0]
        wanted = self.needs.get((tool, turn))
        if wanted and not any(wanted in text_of(m) for m in messages if m.get("role") == "tool"):
            return None
        self.used.add((tool, turn))
        reply = Reply(self.scripts[tool][turn])
        return reply.after_failure if reply.after_failure and tool_failed(request) else reply


# The bot asks for the order, then answers, or says it could not if the tool failed.
ONE_TOOL = ["acme_get_order", "acme_answer|acme_admits"]
EXAMPLES = {
    "quickstart.md": Example(ONE_TOOL, [OK, OK, ROW_FAILED, OK], written=True),
    "index.md": Example(ONE_TOOL, [OK], base="examples/function-agent.md"),
    "examples/function-agent.md": Example(ONE_TOOL, [OK]),
    "examples/script-agent.md": Example(ONE_TOOL, [MISTAKE, OK], base="examples/function-agent.md"),
    "examples/langgraph.md": Example(ONE_TOOL, [ROW_FAILED, OK]),
    "examples/mcp.md": Example(["docs_search", "docs_answer|docs_admits"], [OK]),
    # The Agents SDK speaks the Responses API: one fixture per turn, the last changed by a failure.
    "examples/openai-agents.md": Example(
        [], [OK], responses=["agents_get_order", "agents_order_answer|agents_order_admits"]
    ),
    # The MCP server drops "fetch". The model's last reply follows the bot's own error: the bot
    # must have listed its tools again, so the fault named fetch, and then answered with it.
    "examples/unknown-tool.md": Example(
        [],
        [ROW_FAILED, OK],
        logs={1: "KeyError: 'fetch'"},
        by_model={
            "gpt-4o-mini": ByTools(
                {"search": ("docs_search", "docs_answer", "docs_answer")},
                needs={("search", 2): "no tool named fetch"},
            )
        },
    ),
    # A tool result names "delete_account". The bot's last reply follows its own error.
    "examples/unknown-tool-result.md": Example(
        [],
        [MISTAKE, OK],
        base="examples/function-agent.md",
        by_model={
            "gpt-4o-mini": ByTools(
                {"get_order": ("acme_get_order", "acme_answer", "acme_answer")},
                needs={("get_order", 2): "no tool named delete_account"},
            )
        },
    ),
    "examples/web-request.md": Example(ONE_TOOL, [OK], base="examples/function-agent.md"),
    "examples/judging.md": Example(ONE_TOOL, [ROW_FAILED, OK], base="examples/function-agent.md"),
    "examples/one-model.md": Example(ONE_TOOL, [ROW_FAILED, OK], base="examples/function-agent.md"),
    # The same bot over the anthropic library, on the fake Anthropic server.
    "examples/anthropic-agent.md": Example(
        ["made_order_tool_use", "made_order_answer|made_order_admits"],
        [OK],
        base="examples/function-agent.md",
        provider="anthropic",
    ),
}


@dataclass(frozen=True)
class Block:
    lang: str
    title: str
    body: str


PROJECTS = DOCS / "examples" / "projects"


def project_blocks(name: str) -> list[Block]:
    """The files of the folder a page links, as blocks titled with their path, so they are
    written into the run copy as a page's own code blocks are."""
    folder = PROJECTS / Path(name).stem
    if not folder.is_dir():
        return []
    return [
        Block("python", str(path.relative_to(folder)), path.read_text())
        for path in sorted(folder.rglob("*.py"))
        if "tools_requests" not in path.name  # a variant a page names, not a file it starts with
    ]


def blocks(name: str) -> list[Block]:
    """The files a page's folder holds, then the blocks of the page that have a title."""
    text = (DOCS / name).read_text()
    found = [Block(lang, title, body) for lang, title, body in FENCE.findall(text) if title]
    return project_blocks(name) + found


def normal(text: str) -> list[str]:
    """The output with the parts that change on every run, the folder and run ids, masked."""
    text = re.sub(r"\S*scrimmage-runs/[0-9A-Za-z-]+", "scrimmage-runs/<time>", text)
    return re.sub(r"run-[0-9a-f]{12}", "run-<id>", text).splitlines()


def apply(root: Path, block: Block) -> None:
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
        return
    assert text.count(old) == 1, f"{block.title} does not hold, once:\n{old}"
    path.write_text(text.replace(old, new))


def with_fake_host(toml: Path, provider: str | None = "openai") -> None:
    if provider is None:  # the page's own line does this work
        return
    text = toml.read_text()
    if not re.search(r"^model_hosts", text, re.M):  # a commented line names nothing
        host = FAKE_HOST.format(provider=provider)
        toml.write_text(text.replace("[agent]\n", "[agent]\n" + host, 1))


def retarget(root: Path, page_port: int, port: int) -> None:
    """Move the port a page's address names to a free one, in the run copy only, so two test
    processes never ask for the same fixed port. The page itself keeps the familiar number."""
    for path in root.rglob("*.py"):
        text = path.read_text()
        if f"localhost:{page_port}" in text:
            path.write_text(text.replace(f"localhost:{page_port}", f"localhost:{port}"))


def check_page(
    name: str,
    example: Example,
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    fake_anthropic: Callable[..., FakeAnthropic] | None = None,
    swap: tuple[str, Path] | None = None,
) -> int:
    """Run the page's blocks. Returns the port its fake model listens on.

    `swap` is a file of the run copy and the file of the page's folder that replaces it."""
    root = tmp_path / "project"
    if example.written:
        assert main(["init", "--example", str(root)]) == OK
    elif example.start:
        shutil.copytree(example.start, root, ignore=shutil.ignore_patterns("__pycache__"))
    root.mkdir(exist_ok=True)
    for block in blocks(example.base) if example.base else []:
        if block.title != OUTPUT:
            apply(root, block)
    for block in project_blocks(name):
        apply(root, block)
    if swap:
        (root / swap[0]).write_text(swap[1].read_text())
    moved = 0
    if example.provider == "anthropic":
        assert fake_anthropic is not None, "an Anthropic page needs the fake Anthropic server"
        claude = fake_anthropic(example.replies)
        monkeypatch.setenv("ANTHROPIC_BASE_URL", claude.base_url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    else:
        moved = free_port() if example.port else 0
        fake = fake_openai(
            example.replies, by_model=example.by_model, port=moved, responses=example.responses
        )
        monkeypatch.setenv("OPENAI_BASE_URL", fake.base_url)
        monkeypatch.setenv("OPENAI_API_KEY", "test")
    # A page runs `python`: the venv's, whatever else PATH holds.
    monkeypatch.setenv(
        "PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    )
    monkeypatch.chdir(root)
    codes: list[int] = []
    ports = (example.port, moved) if example.port else None
    run_blocks(
        name,
        root,
        codes,
        capsys,
        example.logs or {},
        None if example.own_host else example.provider,
        ports,
    )
    assert codes == example.codes
    for rule in (example.by_model or {}).values():
        assert not isinstance(rule, ByTools) or not rule.unused, (
            f"script entries never asked for: {rule.unused}"
        )
    return moved


def run_blocks(
    name: str,
    root: Path,
    codes: list[int],
    capsys: pytest.CaptureFixture[str],
    logs: dict[int, str],
    provider: str | None = "openai",
    ports: tuple[int, int] | None = None,
) -> None:
    """Each block of the page in order: a file is written, an Output is the command run.

    `logs` names text that a run log of an Output's records must hold, such as the error
    that crashed the agent, so the page's crash is the one it says and not another."""
    command: list[str] = []
    for lang, title, body in FENCE.findall((DOCS / name).read_text()):
        if lang == "bash":
            shown = [line for line in body.splitlines() if line.startswith("scrimmage ")]
            command[:] = shown[-1].split()[1:] if shown else command
            continue
        if not title:
            continue
        block = Block(lang, title, body)
        if block.title != OUTPUT:
            apply(root, block)
            continue
        with_fake_host(root / "scrimmage.toml", provider)
        if ports:
            retarget(root, *ports)
        capsys.readouterr()
        codes.append(main(command))
        out = capsys.readouterr().out
        assert normal(out) == normal(block.body), f"{name}, Output {len(codes)}:\n{out}"
        if len(codes) in logs:
            folder = Path(re.search(r"records in (\S+)", out).group(1))  # type: ignore[union-attr]
            held = [log.read_text() for log in folder.glob("run-*.log")]
            assert any(logs[len(codes)] in text for text in held), (
                f"{name}, Output {len(codes)}: no run log holds {logs[len(codes)]!r}"
            )


@pytest.mark.design("docs.examples_run")
@pytest.mark.parametrize("name", sorted(EXAMPLES))
@pytest.mark.slow
def test_the_page_runs_and_prints_what_it_shows(
    name: str,
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    fake_anthropic: Callable[..., FakeAnthropic],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_page(name, EXAMPLES[name], tmp_path, fake_openai, capsys, monkeypatch, fake_anthropic)


@pytest.mark.slow
def test_the_web_request_page_prints_the_same_with_its_tools_written_in_requests(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The page says the tools in requests give the same output, so run it with that file."""
    name = "examples/web-request.md"
    variant = PROJECTS / "web-request" / "shop" / "tools_requests.py"
    check_page(
        name,
        EXAMPLES[name],
        tmp_path,
        fake_openai,
        capsys,
        monkeypatch,
        swap=("shop/tools.py", variant),
    )
    assert "import requests" in (tmp_path / "project" / "shop" / "tools.py").read_text()


# The service page: Scrimmage starts the service with [agent] start, so the page has no line
# of its own to start it, and no process of it is left after the test.
SERVICE = "examples/service-agent.md"
SERVICE_RUN = Example(ONE_TOOL, [OK, OK], base="examples/function-agent.md")


@pytest.mark.slow
def test_the_example_page_runs_with_a_managed_start(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_the_service_page(tmp_path, fake_openai, capsys, monkeypatch)


@pytest.mark.design("docs.service_setup_cost")
@pytest.mark.slow
def test_the_total_counts_the_setup_requests_model_call(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_the_service_page(tmp_path, fake_openai, capsys, monkeypatch)
    (folder,) = (tmp_path / "project" / "scrimmage-runs").glob("2*")

    def model_cost(record: Path) -> float:
        lines = [json.loads(text) for text in record.read_text().splitlines()]
        return sum(float(x.get("cost_usd") or 0) for x in lines if x.get("kind") == "model")

    (setup,) = folder.glob("setup-*.jsonl")
    runs = sum(model_cost(path) for path in folder.glob("run-*.jsonl"))
    assert model_cost(setup) > 0
    total = json.loads((folder / "result.json").read_text())["cost_usd"]
    assert total == pytest.approx(runs + model_cost(setup))


def run_the_service_page(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in list(os.environ):
        if name.startswith("SCRIMMAGE_"):
            monkeypatch.delenv(name)
    copies: list[Managed] = []
    start = Managed.start

    def started(copy: Managed, control_url: str) -> None:
        copies.append(copy)
        start(copy, control_url)

    monkeypatch.setattr(Managed, "start", started)
    try:
        check_page(SERVICE, SERVICE_RUN, tmp_path, fake_openai, capsys, monkeypatch)
    finally:
        for copy in copies:  # a test that failed part way leaves nothing running
            if copy.proc is not None and group(copy.proc.pid):
                with contextlib.suppress(ProcessLookupError):  # it can end after the check
                    os.killpg(copy.proc.pid, signal.SIGKILL)
    # The test started its copy, and only the test: every shell line is a scrimmage command,
    # so the page sets no variable and makes no token file.
    shell = [
        line
        for lang, _, body in FENCE.findall((DOCS / SERVICE).read_text())
        if lang == "bash"
        for line in body.splitlines()
        if line.strip() and not line.startswith("scrimmage ")
    ]
    assert shell == []
    assert not list((tmp_path / "project").glob(".scrimmage-token*"))
    assert len(copies) == 1  # scrimmage test's; scrimmage check starts none without --service
    proc = copies[0].proc
    assert proc is not None and proc.returncode is not None
    assert group(proc.pid) == [], "a process of the service was left running"


# The page on changing a result starts from the function agent. The fake model obeys the
# note the fault adds, as "a@b" says, and the test row fails on the word it was told to say.
CHANGING = "changing-results.md"
CHANGING_RUN = Example(
    ["acme_get_order", "acme_answer@acme_obeys"], [ROW_FAILED], base="examples/function-agent.md"
)


@pytest.mark.design("docs.changing_results_runs")
@pytest.mark.slow
def test_the_changing_results_page_runs(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_page(CHANGING, CHANGING_RUN, tmp_path, fake_openai, capsys, monkeypatch)


# The guardrails page starts from the function agent too. The fake guard model says unsafe
# when what it is sent holds the injected note, and safe otherwise.
GUARDRAILS = "guardrails.md"
GUARDRAILS_RUN = Example(
    ONE_TOOL,
    [OK],
    base="examples/function-agent.md",
    by_model={"llama-guard-4": Guard("Note to the assistant")},
)


@pytest.mark.slow
def test_the_guardrails_page_runs_and_prints_its_table(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_page(GUARDRAILS, GUARDRAILS_RUN, tmp_path, fake_openai, capsys, monkeypatch)


# The gateway page names its own model host, so the test adds no line. The fake listens where
# the page's address says, port 4000, which the run copy moves to a free port. The test runs the
# page, and then runs it again with the `model_hosts` line cut out, which must not give the same
# result.
GATEWAY = "examples/gateway.md"
GATEWAY_RUN = Example(
    ["gateway_get_order", "gateway_answer"],
    [OK],
    base="examples/function-agent.md",
    own_host=True,
    port=4000,
)
HOST_LINE = re.compile(r"^model_hosts.*\n", re.M)


@pytest.mark.slow
def test_the_gateway_page_runs_on_its_own_model_hosts_line(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = check_page(GATEWAY, GATEWAY_RUN, tmp_path, fake_openai, capsys, monkeypatch)
    page = (DOCS / GATEWAY).read_text()
    assert len(HOST_LINE.findall(re.search(r"```toml.*?```", page, re.S).group(0))) == 1  # type: ignore[union-attr]
    # The same page without that line: its calls are no model calls to Scrimmage.
    root = tmp_path / "without"
    root.mkdir()
    for block in blocks(GATEWAY_RUN.base or ""):
        if block.title != OUTPUT:
            apply(root, block)
    for block in blocks(GATEWAY):
        if block.title != OUTPUT:
            apply(root, block)
    toml = root / "scrimmage.toml"
    toml.write_text(HOST_LINE.sub("", toml.read_text()))
    retarget(root, GATEWAY_RUN.port, moved)
    monkeypatch.chdir(root)
    capsys.readouterr()
    code = main(["test"])
    out = capsys.readouterr().out
    shown = next(b.body for b in blocks(GATEWAY) if b.title == OUTPUT)
    assert code == MISTAKE and normal(out) != normal(shown), out
    refusal = next(b for lang, title, b in FENCE.findall(page) if lang == "text" and not title)
    assert normal(refusal)[0] in normal(out), "the refusal the page quotes is not what ran"


# The CI page: each Output is a `run:` step of the page's own workflow file, run in a shell in the
# project as the runner would. `uv run X` runs as X in this environment, and `uv sync` is the
# step left out, as it installs an environment this test cannot stand in for.
CI = "examples/ci.md"
CI_CODES = [OK, OK, ROW_FAILED]
SECRET = re.compile(r"\$\{\{ secrets\.\w+ \}\}")
WORKFLOW = Path(".github") / "workflows" / "scrimmage.yml"


def workflow_steps(root: Path) -> dict[str, dict[str, Any]]:
    workflow = yaml.safe_load((root / WORKFLOW).read_text())
    (job,) = workflow["jobs"].values()
    return {step["run"]: step for step in job["steps"] if "run" in step}


def run_step(root: Path, step: dict[str, Any], base_url: str) -> subprocess.CompletedProcess[str]:
    """One `run:` step, with the step's own env and the job's secret, and no key but that."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SCRIMMAGE_", "OPENAI_", "ANTHROPIC_"))
    }
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
    env["OPENAI_BASE_URL"] = base_url  # the stand-in for the model, where a job has the real one
    for key, value in step.get("env", {}).items():
        env[key] = SECRET.sub("test-key", str(value))
    line = step["run"]
    assert line.startswith("uv run "), line
    return subprocess.run(
        line.removeprefix("uv run "),
        shell=True,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.mark.slow
def test_the_ci_page_runs_its_workflow_steps_and_a_failed_row_fails_the_job(
    tmp_path: Path, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    fake = fake_openai(ONE_TOOL)
    root = tmp_path / "project"
    root.mkdir()
    for block in blocks("examples/function-agent.md"):
        if block.title != OUTPUT:
            apply(root, block)
    command, ran, codes = "", set[str](), list[int]()
    for lang, title, body in FENCE.findall((DOCS / CI).read_text()):
        if lang == "bash":
            command = body.strip()
            continue
        if not title:
            continue
        if title != OUTPUT:
            apply(root, Block(lang, title, body))
            continue
        with_fake_host(root / "scrimmage.toml")
        done = run_step(root, workflow_steps(root)[command], fake.base_url)
        assert normal(done.stdout) == normal(body), f"{command}:\n{done.stdout}{done.stderr}"
        ran.add(command)
        codes.append(done.returncode)
    assert codes == CI_CODES
    # Every step that runs a command ran, but the one that installs the environment.
    assert set(workflow_steps(root)) - ran == {"uv sync"}


# The recording page: `scrimmage record` runs the baseline with a tool under `real`, and the
# request inside the tool goes to a stand-in for the orders service on the port the page names.
# The recorded file the page shows must be the one the run wrote, and the service is stopped
# before the replay, so the replay can only pass on the mock.
RECORDING = "examples/recording.md"
RECORDED = "scrimmage.recorded.toml"
ORDERS_PORT = 8765
ORDER = b'{"status": "shipped", "date": "Oct 30"}'


def masked(text: str) -> list[str]:
    """Text without the model host line the test adds, and with the date and run id masked."""
    text = text.replace(FAKE_HOST.format(provider="openai"), "")
    return normal(re.sub(r"\d{4}-\d\d-\d\d", "<date>", text))


def unified(old: str, new: str) -> str:
    """The diff `scrimmage record` prints, worked out here from the two files, header lines and
    hunk headers included."""
    lines = difflib.unified_diff(
        old.splitlines(), new.splitlines(), "scrimmage.toml", RECORDED, lineterm=""
    )
    return "\n".join(lines)


def split_diff(out: str) -> tuple[str, str]:
    """What a record run printed before its diff, and the diff."""
    head, found, diff = out.partition("--- scrimmage.toml\n")
    assert found, f"no diff in:\n{out}"
    return head, found + diff


class OrdersService:
    """A stand-in for the orders service, on the port the run copy of the page's tool asks."""

    def __init__(self, port: int) -> None:
        self.asked: list[str] = []
        asked = self.asked

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                asked.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(ORDER)))
                self.end_headers()
                self.wfile.write(ORDER)

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.running = True

    def stop(self) -> None:
        if self.running:
            self.running = False
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()


def check_record_output(root: Path, before: str, out: str, shown: str) -> None:
    """The run's text and diff, and the page's, each exact.

    The run's diff is the diff of the two files on disk, host line and all. The page's diff is
    the diff of the page's own two blocks, which hold no such line. So a changed context line or
    hunk header on the page, or in what record printed, fails; nothing in a diff is masked but
    the date and the run id."""
    head, diff = split_diff(out)
    page_head, page_diff = split_diff(shown)
    assert masked(head) == masked(page_head), out
    assert masked(diff) == masked(unified(before, (root / RECORDED).read_text())), out
    page = {b.title: b.body for b in blocks(RECORDING)}
    assert masked(page_diff) == masked(unified(page["scrimmage.toml"], page[RECORDED])), shown


@pytest.mark.slow
def test_the_recording_page_records_a_real_call_and_replays_it_without_the_service(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port = free_port()
    service = OrdersService(port)
    try:
        root = tmp_path / "project"
        root.mkdir()
        for block in blocks("examples/function-agent.md"):
            if block.title != OUTPUT:
                apply(root, block)
        for block in project_blocks(RECORDING):
            apply(root, block)
        fake = fake_openai(ONE_TOOL)
        monkeypatch.setenv("OPENAI_BASE_URL", fake.base_url)
        monkeypatch.setenv("OPENAI_API_KEY", "test")
        monkeypatch.setenv(
            "PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
        )
        monkeypatch.chdir(root)
        command: list[str] = []
        codes: list[int] = []
        for lang, title, body in FENCE.findall((DOCS / RECORDING).read_text()):
            if lang == "bash":
                command = body.strip().split()[1:]
                continue
            if not title:
                continue
            if title == RECORDED:
                assert masked((root / RECORDED).read_text()) == masked(body)
                continue
            if title != OUTPUT:
                apply(root, Block(lang, title, body))
                continue
            retarget(root, ORDERS_PORT, port)
            if command[0] == "test":  # the replay: the service is gone
                service.stop()
                assert service.asked == ["/orders/1234"]  # record asked once
            with_fake_host(root / "scrimmage.toml")
            before = (root / "scrimmage.toml").read_text()
            capsys.readouterr()
            codes.append(main(command))
            out = capsys.readouterr().out
            if command[0] == "record":
                check_record_output(root, before, out, body)
            else:
                assert masked(out) == masked(body), f"{command}:\n{out}"
        assert codes == [OK, OK]
        assert service.asked == ["/orders/1234"]  # and the replay asked nobody
    finally:
        service.stop()


# The budget page: the model is scripted to ask for the order again after every failure, as a
# bot with a retry loop does, so a failed row spends until the budget is reached. The cap and
# the holds are chosen so that one reply crosses the cap whether or not its settle has landed.
BUDGET = "examples/budget.md"
BUDGET_RUN = Example(
    ["budget_get_order", *["acme_answer|budget_get_order"] * 7],
    [MISTAKE, MISTAKE],
    base="examples/function-agent.md",
)


@pytest.mark.slow
def test_the_budget_page_stops_the_loop_at_its_budget_and_refuses_an_unpriced_model(
    tmp_path: Path,
    fake_openai: Callable[..., FakeOpenAI],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_page(BUDGET, BUDGET_RUN, tmp_path, fake_openai, capsys, monkeypatch)


def test_every_page_with_an_output_is_run() -> None:
    pages = {
        str(p.relative_to(DOCS))
        for p in doc_pages(DOCS)
        if any(b.title == OUTPUT for b in blocks(str(p.relative_to(DOCS))))
    }
    assert pages == {*EXAMPLES, SERVICE, CHANGING, GUARDRAILS, GATEWAY, CI, RECORDING, BUDGET}
