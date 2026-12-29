"""scrimmage record from start to end, with a small agent and a local web service."""

import contextlib
import dataclasses
import difflib
import hashlib
import itertools
import json
import os
import re
import signal
import threading
import time
import tomllib
import tracemalloc
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import scrimmage
from conftest import Project, TimeLimit
from fakes.openai_server import FakeOpenAI
from scrimmage import capture, toml_write
from scrimmage import config as settings
from scrimmage import record as recording
from scrimmage import runner as running
from scrimmage.cli import main
from scrimmage.control import ControlServer
from test_cli_json import validate
from test_record_units import loaded, result_for

pytestmark = pytest.mark.slow

SK = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"

Route = tuple[int, dict[str, str], bytes]  # status, headers, body
JSON = {"content-type": "application/json"}
OK_REPLY: Route = (200, JSON, b'{"ok": true}')
DOWN_REPLY: Route = (503, JSON, b'{"error": "down"}')
PNG_REPLY: Route = (200, {"content-type": "image/png"}, b"\x89PNG\r\n\x1a\n\xff\xfe")


class Service:
    """A local web service that remembers the requests it got."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.dynamic: dict[str, Callable[[str, bytes], Route]] = {}  # from the query and the body
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def serve(self) -> None:
                path, _, query = self.path.partition("?")
                outer.requests.append((self.command, path))
                request_body = self.rfile.read(int(self.headers.get("content-length") or 0))
                if path in outer.dynamic:
                    status, headers, body = outer.dynamic[path](query, request_body)
                else:
                    status, headers, body = outer.routes.get(path, (404, {}, b"no route"))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    with contextlib.suppress(OSError):  # the client may stop reading early
                        self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                """Print nothing."""

            do_GET = do_HEAD = do_POST = serve

        self.server = ThreadingHTTPServer(("localhost", 0), Handler)
        self.url = f"http://localhost:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def json(self, path: str, value: object, status: int = 200) -> None:
        self.routes[path] = (status, JSON, json.dumps(value).encode())

    def in_turn(self, path: str, *replies: Route) -> None:
        """Give each request the next reply. The last reply repeats."""
        left = itertools.chain(replies, itertools.repeat(replies[-1]))
        self.dynamic[path] = lambda query, body: next(left)

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


BOT_HEAD = """
import asyncio, json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
import httpx

SERVICE = os.environ.get("SERVICE", "")

def http_get(path, **kwargs):
    return httpx.get(SERVICE + path, timeout=30, **kwargs)
"""
ONE_TEST = '[[test]]\nname     = "t"\nquestion = "q"\nexpect   = ["ok"]\n'
MODEL_HOST = 'model_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'


@dataclass
class Result:
    """What one scrimmage record --json command gave."""

    code: int
    doc: dict[str, Any]
    out: str
    err: str
    out_path: Path

    @property
    def test(self) -> dict[str, Any]:
        """The JSON of the first test."""
        return next(iter(self.doc["tests"]))

    def manual(self, code: str | None = None) -> list[dict[str, Any]]:
        """The calls left for the team to mock by hand."""
        return [m for m in self.test["manual"] if code in (None, m["code"])]

    def skipped(self, code: str) -> list[dict[str, Any]]:
        return [s for s in self.test["skipped"] if s["code"] == code]

    def mocks(self) -> list[dict[str, Any]]:
        """The mocks of the first test in the file record wrote."""
        tests = tomllib.loads(self.out_path.read_text())["test"]
        return next(iter(tests)).get("mock", [])

    def web_paths(self) -> list[str]:
        return [m["path"] for m in self.mocks() if "path" in m]

    def counts(self) -> tuple[int, int]:
        """The calls seen and the calls written."""
        return self.doc["numbers"]["calls_seen"], self.doc["numbers"]["calls_written"]

    def run_ids(self) -> list[str]:
        return [run["run"] for run in self.test["runs"]]


@dataclass
class Team:
    """A team's folder with an agent, a scrimmage.toml and a web service."""

    project: Project
    service: Service

    @property
    def root(self) -> Path:
        return self.project.root

    @property
    def toml(self) -> Path:
        return self.project.toml

    @property
    def out_path(self) -> Path:
        return self.root / "scrimmage.recorded.toml"

    @property
    def run_files(self) -> list[Path]:
        return list(self.root.glob("scrimmage-runs/*/*.jsonl"))

    def write(
        self,
        code: str,
        tools: list[str] | None = None,
        real: tuple[str, ...] | None = None,
        tests: str | None = None,
        agent_extra: str = "",
    ) -> None:
        """Write the agent and its config. Every tool is under real unless real is given."""
        (self.root / "bot.py").write_text(BOT_HEAD + code)
        tools_line = "" if tools is None else f"tools    = {json.dumps(tools)}\n"
        if real is None:
            real = tuple("tool:" + re.split(r"[:.]", tool)[-1] for tool in tools or [])
        # Most agents here make no model call, and a budget would then be a mistake.
        budget = "" if "max_cost_usd" in agent_extra else 'max_cost_usd = "none"\n'
        self.toml.write_text(
            f'[agent]\nfunction = "bot:answer"\n{tools_line}'
            f"real     = {json.dumps(real)}\n{budget}{agent_extra}\n{tests or ONE_TEST}"
        )

    def run_command(self, *arguments: str | Path) -> tuple[int, str, str]:
        self.project.monkeypatch.setenv("SERVICE", self.service.url)
        self.project.capsys.readouterr()  # drop what an earlier command printed
        code = main([str(argument) for argument in arguments])
        printed = self.project.capsys.readouterr()
        return code, printed.out, printed.err

    def record(self, *flags: str) -> Result:
        code, out, err = self.run_command("record", self.toml, "--json", *flags)
        return Result(code, json.loads(out), out, err, self.out_path)

    def record_text(self, *flags: str) -> tuple[int, str]:
        code, out, _ = self.run_command("record", self.toml, *flags)
        return code, out

    def test_output(self) -> tuple[int, str]:
        """Run scrimmage test on the file record wrote, and count its web requests from zero."""
        self.service.requests.clear()
        code, out, _ = self.run_command("test", self.out_path)
        return code, out


@pytest.fixture
def team(project: Project) -> Iterator[Team]:
    service = Service()
    yield Team(project, service)
    service.stop()


def read_lines(run_file: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in run_file.read_text().splitlines()]


ORDER_BOT = """
def get_order(order_id):
    return {"order_id": order_id, "status": "shipped"}

def answer(question):
    get_order("1")
    return "ok"
"""

# What record runs, and the file it writes.


def test_one_baseline_run_and_a_copy_of_the_file_with_the_mocks_added(team: Team) -> None:
    team.write(
        ORDER_BOT,
        ["bot:get_order"],
        tests=(
            f"# a comment that stays\n{ONE_TEST}"
            '[[test.fault]]\ncall = "tool:get_order"\ndo   = "timeout"\nwhen = "first 1"\n'
            '[[test.fault]]\ncall = "tool:get_order"\ndo   = "error"\nwhen = "first 1"\n'
            "# a trailing comment that stays\n"
        ),
        agent_extra="runs     = 3\n",
    )
    team_text, team_time = team.toml.read_text(), team.toml.stat().st_mtime_ns
    result = team.record()
    assert result.code == 0, result.out
    assert team.toml.read_text() == team_text and team.toml.stat().st_mtime_ns == team_time

    # The file asks for 3 runs and 2 faults, and record makes one run with no fault.
    (run_file,) = team.run_files
    lines = read_lines(run_file)
    (call,) = [line for line in lines if "call" in line]
    assert call["action"] == "real" and "recorded" in call and "fault" not in call
    schema = json.loads((Path(scrimmage.__file__).parent / "schemas/record.v1.json").read_text())
    for line in lines:
        assert line.get("row", "baseline") == "baseline"
        jsonschema.Draft202012Validator(schema).validate(line)

    # The new file is the team's file plus one mock, with every line and comment in order.
    new_text = team.out_path.read_text()
    new_doc = tomllib.loads(new_text)
    assert new_doc["test"][0].pop("mock") == [
        {
            "call": "tool:get_order",
            "recorded": True,
            "args": {"order_id": "1"},
            "returns": {"order_id": "1", "status": "shipped"},
        }
    ]
    assert new_doc == tomllib.loads(team_text)
    changes = difflib.ndiff(team_text.splitlines(), new_text.splitlines())
    assert not [line for line in changes if line.startswith("- ")]
    assert new_text.count("Written by scrimmage record") == 1

    validate(result.doc)
    assert result.err == ""
    assert (result.doc["command"], result.doc["exit"], result.doc["status"]) == ("record", 0, "ok")
    assert result.doc["out"] == str(team.out_path)
    assert result.counts() == (1, 1)
    assert any("customer data" in w["message"] for w in result.doc["warnings"])


def test_a_carried_fault_is_never_run_by_record(team: Team) -> None:
    """A fault that changes a real value must not change the value record saves."""
    team.write(
        ORDER_BOT,
        ["bot:get_order"],
        tests=(
            f"{ONE_TEST}"
            '[[test.fault]]\ncall = "tool:get_order"\ndo = "append"\ntext = "INJECTED"\n'
            'forbid = ["x"]\n'
            '[[test.fault]]\ncall = "tool:get_order"\ndo = "replace"\nfind = "shipped"\n'
            'text = "INJECTED"\n'
            '[[test.fault]]\ncall = "tool:get_order"\ndo = "slow 30s"\nforbid = ["x"]\n'
        ),
    )
    result = team.record()
    assert result.code == 0, result.out
    (run_file,) = team.run_files
    (call,) = [line for line in read_lines(run_file) if "call" in line]
    assert call["action"] == "real" and not {"fault", "under", "changed"} & set(call)
    assert [m["returns"] for m in result.mocks()] == [{"order_id": "1", "status": "shipped"}]


def test_one_run_gives_exactly_the_saved_output(team: Team) -> None:
    """The JSON and the text are compared whole with fixtures/record_default.json."""
    team.service.json("/stock/1", {"count": 3})
    team.write(
        """
def get_order(order_id):
    return {"order_id": order_id, "status": "shipped"}

def stock(sku):
    return http_get(f"/stock/{sku}").json()["count"]

def answer(question):
    get_order("1")
    return f"ok {stock('1')}"
""",
        ["bot:get_order", "bot:stock"],
    )
    result = team.record()
    code, text = team.record_text()
    assert (result.code, code) == (0, 0)

    # The saved JSON has no fields about several runs.
    test = result.test
    for name in ("runs", "not_started", "argument_sets"):
        del test[name]
    for written in test["written"]:
        del written["runs"]
    calls_seen, calls_written = result.counts()
    doc = {
        "numbers": {"calls_seen": calls_seen, "calls_written": calls_written},
        "out": result.doc["out"],
        "tests": [test],
    }
    saved = json.loads((Path(__file__).parent / "fixtures/record_default.json").read_text())
    assert without_changing_parts(json.dumps(doc, indent=1, sort_keys=True), team) == saved["json"]
    assert without_changing_parts(text, team) == saved["text"]


def without_changing_parts(text: str, team: Team) -> str:
    """Replace the folder, run ids and dates, which differ in every run."""
    text = text.replace(str(team.root), "ROOT")
    text = re.sub(r"run-[0-9a-f]{12}", "RUN", text)
    text = re.sub(r"scrimmage-runs/[0-9TZ]+-[0-9a-f]+", "scrimmage-runs/FOLDER", text)
    return re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", text)


def test_every_kind_of_call_gets_a_mock(team: Team, tmp_path: Path) -> None:
    log = tmp_path / "docs.log"
    for name, value in {
        "DOCS_SERVER": str(Path(__file__).parent / "fakes/docs_server.py"),
        "DOCS_LOG": str(log),
        "DOCS_MODE": "two",  # the note tool returns two texts, which no mock can give back
        "DOCS_TRANSPORT": "stdio",
    }.items():
        team.project.monkeypatch.setenv(name, value)
    team.service.json("/stock", {"n": 1})
    team.write(
        """
from acme.docs_bot import connected

def plain(key):
    return {"plain": key}

class Box:
    def lookup(self, key):
        return {"box": key}

def with_get(key):
    return http_get("/stock").json()

def spawning(key):
    code = "import httpx, os; httpx.get(os.environ['SERVICE'] + '/stock', timeout=30)"
    subprocess.run([sys.executable, "-c", code], check=True)
    return "child done"

def answer(question):
    plain("x")
    Box().lookup("y")
    with_get("w")
    spawning("v")
    async def go():
        async with connected() as session:
            await session.list_tools()
            await session.call_tool("search", {"q": "refunds"})
            await session.call_tool("note", {"q": "x"})
    asyncio.run(go())
    return "ok"
""",
        ["bot:plain", "bot:Box.lookup", "bot:with_get", "bot:spawning"],
        (
            "tool:plain",
            "tool:lookup",
            "tool:with_get",
            "tool:spawning",
            "mcp:docs/search",
            "mcp:docs/note",
        ),
    )
    result = team.record()
    assert result.code == 1, result.out
    assert {m["call"] for m in result.mocks()} == {
        "tool:plain",
        "tool:lookup",
        "http:localhost",
        "tool:spawning",
        "mcp:docs/search",
    }
    assert [(m["call"], m["code"]) for m in result.manual()] == [("mcp:docs/note", "unsavable")]
    # The request of the child process belongs to no tool.
    assert [s["path"] for s in result.skipped("outside_tool")] == ["/stock"]

    code, out = team.test_output()
    assert code == 0, out
    assert team.service.requests == []
    assert log.read_text().count("search") == 1  # only the recording reached the MCP server


def test_a_langchain_tool_is_recorded_with_no_tools_list(team: Team) -> None:
    team.write(
        """
from langchain_core.tools import tool as langchain_tool

@langchain_tool
def chained(key: str) -> str:
    \"\"\"A LangChain tool.\"\"\"
    return "chain " + key

def answer(question):
    return "ok " + chained.invoke({"key": "z"})
""",
        real=("tool:chained",),
    )
    result = team.record()
    assert result.code == 0, result.out
    assert [(m["call"], m["returns"]) for m in result.mocks()] == [("tool:chained", "chain z")]
    code, out = team.test_output()
    assert code == 0, out


def test_the_web_requests_of_a_tool_are_mocked_and_its_code_still_runs(team: Team) -> None:
    team.service.json("/a", {"a": 1})
    team.service.json("/b", {"b": 2})
    team.write(
        """
async def fetch_a(key):
    async with httpx.AsyncClient() as client:
        await asyncio.sleep(0.2)
        return (await client.get(SERVICE + "/a")).json()

async def fetch_b(key):
    async with httpx.AsyncClient() as client:
        reply = await client.get(SERVICE + "/b")
        await asyncio.sleep(0.2)
        return reply.json()

def answer(question):
    async def go():
        return await asyncio.gather(fetch_a("x"), fetch_b("y"))
    a, b = asyncio.run(go())
    return f"ok {a['a']} {b['b']}"
""",
        ["bot:fetch_a", "bot:fetch_b"],
        tests=ONE_TEST.replace('"ok"', '"ok 1 2"'),
    )
    result = team.record()
    assert result.code == 0, result.out
    web = {"call": "http:localhost", "method": "GET", "recorded": True, "status": 200}
    assert sorted(result.mocks(), key=lambda mock: mock["path"]) == [
        {**web, "path": "/a", "json": {"a": 1}},
        {**web, "path": "/b", "json": {"b": 2}},
    ]
    # The two tools run at once, and each request still belongs to the tool that made it.
    (run_file,) = team.run_files
    calls = [line for line in read_lines(run_file) if "call" in line]
    tools = {line["call"]: line["call_id"] for line in calls if line["kind"] == "tool"}
    parents = {line["path"]: line["parent"] for line in calls if line["kind"] == "http"}
    assert parents == {"/a": tools["tool:fetch_a"], "/b": tools["tool:fetch_b"]}

    code, out = team.test_output()
    assert code == 0, out
    assert team.service.requests == []


def test_the_new_file_says_where_it_and_each_mock_came_from(team: Team) -> None:
    team.write(
        f"""
def get_order(order_id):
    return {{"id": order_id}}

def with_key(key):
    return {{"seen": True}}

def with_password(password):
    return {{"seen": True}}

def answer(question):
    get_order("1")
    with_key("{SK}")
    with_password("hunter2")
    return "ok"
""",
        ["bot:get_order", "bot:with_key", "bot:with_password"],
        ("tool:*",),
    )
    team.toml.write_text("#:schema ./scrimmage.schema.json\n" + team.toml.read_text())
    code, out = team.record_text()
    assert code == 1, out
    assert "warning: every tool that is not mocked runs for real" in out
    assert "is under real and now has a mock" not in out  # only for a tool named under real

    text = team.out_path.read_text()
    first, second = text.splitlines()[:2]
    assert first == "#:schema ./scrimmage.schema.json"
    assert second.startswith("# Written by scrimmage record from scrimmage.toml on ")
    source = r'^# scrimmage record, .* run-\w+: tool:get_order with {"order_id": "1"}'
    assert re.search(source, text, re.MULTILINE)
    assert SK not in text and "hunter2" not in text
    assert '# tool:with_key with {"key": "[secret removed]"}' in text
    assert '# tool:with_password with {"password": "[secret removed]"}' in text


def test_350_calls_in_a_loop_are_all_written_with_a_warning_about_the_size(team: Team) -> None:
    team.write(
        """
def lookup(n):
    return {"n": n}

def answer(question):
    for i in range(350):
        lookup(i)
    return "ok"
""",
        ["bot:lookup"],
    )
    result = team.record()
    assert result.code == 0, result.out
    assert result.counts() == (350, 350)
    assert any("too long to review at once" in w["message"] for w in result.doc["warnings"])


# Flags that stop record before any run.


def test_a_flag_that_names_nothing_stops_before_any_run(team: Team) -> None:
    team.write(
        "def refund(o):\n    return 'x'\n\ndef answer(q):\n    return refund('1')\n",
        ["bot:refund"],
        (),
        tests=ONE_TEST + '[[test.mock]]\ncall = "tool:refund"\nreturns = "done"\n',
    )
    for flags in (["--test", "nope"], ["--refresh", "tool:refund"]):
        result = team.record(*flags)
        assert result.code == 2
        assert flags[1] in result.doc["mistakes"][0]["message"]
        assert result.doc["out"] is None
        assert team.run_files == []
        validate(result.doc)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("0", "--runs: expected a whole number of 1 or more"),
        ("1.5", "--runs: expected a whole number of 1 or more"),
        ("1_0", "--runs: expected a whole number of 1 or more"),  # int() takes this one
        ("\uff15", "--runs: expected a whole number of 1 or more"),  # a full-width 5
        ("1001", "--runs: at most 1000"),
    ],
)
def test_runs_must_be_a_whole_number_from_1_to_1000(team: Team, value: str, message: str) -> None:
    team.write("def answer(q):\n    return 'ok'\n")
    result = team.record("--runs", value)
    assert result.code == 2
    assert [m["message"] for m in result.doc["mistakes"] if message in m["message"]], result.out
    code, out = team.record_text("--runs", value)
    assert (code, out) == (2, "")
    assert team.run_files == [] and not team.out_path.exists()


def test_more_than_one_run_with_real_tools_and_no_budget_is_refused(team: Team) -> None:
    team.write(ORDER_BOT, ["bot:get_order"])
    result = team.record("--runs", "2")
    assert result.code == 2 and result.doc["out"] is None
    (mistake,) = result.doc["mistakes"]
    for part in ("tool:get_order", "max_cost_usd", "--runs 1"):
        assert part in mistake["message"]
    assert team.run_files == []


# Which web replies are copied.


def test_the_reply_forms_a_web_mock_can_take(team: Team) -> None:
    team.service.routes = {
        "/json": (200, {**JSON, "set-cookie": "a=b"}, b'{"ok": true, "n": 1}'),
        "/null": (200, JSON, b'{"v": null}'),
        "/badjson": (200, JSON, b"not json{"),
        "/password": (200, JSON, b'{"password": "hunter2", "v": 1}'),
        "/password_and_null": (200, JSON, b'{"password": "hunter2", "v": null}'),
        "/text": (200, {"content-type": "text/plain"}, f"key {SK}".encode()),
        "/head": (200, JSON, b"{}"),
    }
    team.write(
        """
def call_all(name):
    results = [http_get(p).text for p in ("/json", "/null", "/badjson", "/password", "/text")]
    httpx.head(SERVICE + "/head", timeout=30)
    return results

def password_and_null(name):
    return http_get("/password_and_null").text

def answer(question):
    call_all("x")
    password_and_null("y")
    return "ok"
""",
        ["bot:call_all", "bot:password_and_null"],
    )
    result = team.record()
    assert result.code == 1, result.out
    get = {"call": "http:localhost", "method": "GET", "recorded": True, "status": 200}
    assert {mock.pop("path"): mock for mock in result.mocks()} == {
        "/json": {**get, "json": {"ok": True, "n": 1}},
        "/null": {**get, "text": '{"v": null}', "headers": JSON},
        "/badjson": {**get, "text": "not json{", "headers": JSON},
        "/password": {**get, "json": {"password": "[secret removed]", "v": 1}},
        "/text": {**get, "text": "key [secret removed]"},
        "/head": {**get, "method": "HEAD"},
    }
    assert [m["path"] for m in result.manual("secret_changed_shape")] == ["/password_and_null"]
    text = team.out_path.read_text()
    assert "hunter2" not in text and SK not in text
    removed = {w["path"]: w["removed"] for w in result.test["written"]}
    assert removed["/password"] == [{"key": "password", "rule": "key_name"}]
    assert removed["/text"] == [{"key": None, "rule": "pattern"}]

    code, out = team.test_output()
    assert code == 0, out


def test_replies_a_mock_must_not_copy_stay_real(team: Team) -> None:
    copied = {200, 404, 409, 422}
    not_copied = {301, 401, 403, 407, 408, 429, 503}
    for status in copied | not_copied:
        team.service.json(f"/{status}", {"status": status}, status=status)
    team.service.json(f"/users/{SK}", {"id": 1})
    team.write(
        f"""
def scan(name):
    return [http_get(f"/{{status}}").status_code for status in {sorted(copied | not_copied)}]

def with_secret(name):
    return http_get("/users/{SK}").json()

def down(name):
    return httpx.get("http://localhost:1/x", timeout=0.5).json()

def answer(question):
    scan("x")
    with_secret("y")
    try:
        down("z")
    except httpx.ConnectError:
        pass
    return "ok"
""",
        ["bot:scan", "bot:with_secret", "bot:down"],
    )
    result = team.record()
    assert result.code == 1, result.out
    assert set(result.web_paths()) == {f"/{status}" for status in copied}
    assert {m["path"] for m in result.manual("status")} == {f"/{status}" for status in not_copied}
    assert "tool:scan" not in {m["call"] for m in result.mocks()}
    assert result.manual("secret_changed_shape") and SK not in result.out
    raised = result.manual("raised")
    assert {m["call"] for m in raised} == {"tool:down", "http:localhost"}
    assert any("ConnectError" in m["message"] for m in raised)


def test_a_tool_is_mocked_when_the_reply_to_its_request_cannot_be(team: Team) -> None:
    team.service.routes = {
        "/png": PNG_REPLY,
        "/compressed": (200, {"content-encoding": "compress"}, b"\x1f\x9d\x90compressed"),
        "/old": (301, {"location": "/new"}, b""),
        "/new": OK_REPLY,
        "/long": (200, {"content-type": "text/plain"}, b"x" * (1024 * 1024)),
    }
    team.write(
        """
def picture(name):
    http_get("/png")
    return "a picture"

def compressed(name):
    http_get("/compressed")
    return "compressed"

def redirected(name):
    return http_get("/old", follow_redirects=True).json()

def stops_reading(name):
    with httpx.stream("GET", SERVICE + "/long", timeout=30) as reply:
        return len(next(reply.iter_bytes(chunk_size=1024)))

def answer(question):
    for tool in (picture, compressed, redirected, stops_reading):
        tool("x")
    return "ok"
""",
        ["bot:picture", "bot:compressed", "bot:redirected", "bot:stops_reading"],
    )
    result = team.record()
    assert result.code == 1, result.out
    tools = ["tool:picture", "tool:compressed", "tool:redirected", "tool:stops_reading"]
    assert [m["call"] for m in result.mocks()] == tools
    assert result.counts() == (4, 4)
    assert [(m["path"], m["code"]) for m in result.manual()] == [
        ("/png", "binary"),
        ("/compressed", "binary"),
        ("/old", "status"),
        ("/long", "incomplete_reply"),
    ]
    for tool, entry in zip(tools, result.manual(), strict=True):
        assert tool in entry["instead"]
    assert "A mock of tool:picture" in team.out_path.read_text()

    code, out = team.record_text()
    assert code == 1
    assert out.count("\ninstead: t: http:localhost: ") == 4 and "\nby hand: " not in out
    code, out = team.test_output()
    assert code == 0, out
    assert team.service.requests == []


def test_a_reply_over_the_size_cap_is_listed_and_never_read_into_memory(
    team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    team.service.json("/fits", "z" * (60 * 1024))
    team.service.json("/big", "x" * (70 * 1024))
    team.service.json("/huge", "y" * (12 * 1024 * 1024))
    # The size in the file counts, and there each of these newlines takes two bytes.
    team.service.routes["/newlines"] = (200, {"content-type": "text/plain"}, b"\n" * 40000)
    team.write(
        """
def fetch(path):
    http_get(path)
    return "fetched"

def answer(question):
    for path in ("/fits", "/big", "/huge", "/newlines"):
        fetch(path)
    return "ok"
""",
        ["bot:fetch"],
    )
    peaks: list[int] = []
    real_finish = recording.finish

    def measured(*args: Any, **kwargs: Any) -> Any:
        tracemalloc.start()
        found = real_finish(*args, **kwargs)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        return found

    monkeypatch.setattr(recording, "finish", measured)
    result = team.record()
    assert result.code == 1, result.out
    assert result.web_paths() == ["/fits"]
    messages = {m["path"]: m["message"] for m in result.manual("too_large")}
    assert set(messages) == {"/big", "/huge", "/newlines"}
    assert "80002 bytes" in messages["/newlines"]
    assert max(peaks) < 2 * 1024 * 1024


def test_a_request_outside_any_tool_is_skipped_and_never_changes_the_exit_code(
    team: Team,
) -> None:
    team.service.json("/a", {"a": 1})
    team.service.json("/b", {"b": 1})
    team.service.json("/v1/secret/data/db", {"value": "x"})
    team.write(
        """
def in_pool(key):
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: http_get("/a").json()).result()

def answer(question):
    in_pool("x")
    http_get("/v1/secret/data/db")
    http_get("/b")
    return "ok"
""",
        ["bot:in_pool"],
    )
    result = team.record()
    assert result.code == 0, result.out
    assert [m["call"] for m in result.mocks()] == ["tool:in_pool"]
    assert result.manual() == []
    assert {s["path"] for s in result.skipped("outside_tool")} == {"/a", "/b"}
    assert [s["path"] for s in result.skipped("credential")] == ["/v1/secret/data/db"]
    # The credential request is not counted. The tool, /a and /b are.
    assert result.counts() == (3, 1)

    _, text = team.record_text()
    assert "/v1/secret/data/db: a credential request is never recorded; it runs for real" in text
    assert "/b: made outside any real tool call; it runs for real in the test" in text

    code, out = team.test_output()
    assert code == 0, out
    assert ("GET", "/a") not in team.service.requests


def test_web_calls_are_grouped_by_method_and_path_and_told_apart_by_query_and_body(
    team: Team,
) -> None:
    team.service.dynamic["/search"] = lambda query, body: (200, JSON, json.dumps(query).encode())
    team.service.dynamic["/graphql"] = lambda query, body: (200, JSON, body)
    team.service.in_turn("/changes", (200, JSON, b'{"n": 1}'), (200, JSON, b'{"n": 2}'))
    team.service.in_turn("/goes_down", OK_REPLY, DOWN_REPLY)
    team.service.json("/orders/1", {"id": 1})
    team.service.json("/orders/2", {"id": 2})
    team.write(
        """
def search(text):
    return http_get(f"/search?q={text}").json()

def graphql(query):
    return httpx.post(SERVICE + "/graphql", json={"query": query}, timeout=30).json()

def changes(key):
    return http_get("/changes").json()

def order(order_id):
    return http_get(f"/orders/{order_id}").json()

def goes_down(key):
    http_get("/goes_down")
    http_get("/goes_down")

def answer(question):
    for tool in (search, graphql, changes, order):
        tool("1")
        tool("2")
    goes_down("1")
    return "ok"
""",
        ["bot:search", "bot:graphql", "bot:changes", "bot:order", "bot:goes_down"],
        (
            "tool:search",
            "tool:graphql",
            "tool:changes",
            "tool:order",
            "tool:goes_down",
            "http:localhost POST /graphql",
        ),
    )
    result = team.record()
    assert result.code == 1, result.out
    # The good reply of /goes_down is kept, as both calls are in one run.
    assert result.web_paths() == ["/orders/1", "/orders/2", "/goes_down"]
    assert {m["path"]: m["code"] for m in result.manual()} == {
        "/search": "differs",
        "/graphql": "differs",
        "/changes": "nondeterministic",
        "/goes_down": "status",
    }
    tools = [m["call"] for m in result.mocks() if m["call"].startswith("tool:")]
    assert tools == ["tool:search"] * 2 + ["tool:graphql"] * 2 + ["tool:changes"] * 2


# Which tool calls are copied.


def test_calls_with_the_same_arguments_share_a_mock_if_their_results_agree(team: Team) -> None:
    team.write(
        """
COUNT = [0]

def get_order(order_id):
    return {"status": "shipped"}

def changes(key):
    COUNT[0] += 1
    return COUNT[0]

def fails_later(key):
    COUNT[0] += 1
    if COUNT[0] > 3:
        raise ValueError("second call")
    return {"ok": True}

def none_later(key):
    COUNT[0] += 1
    return {"v": None if COUNT[0] > 5 else 1}

def answer(question):
    for order_id in ("1", "1", 1, 1.0, True):
        get_order(order_id)
    changes("a")
    changes("a")
    fails_later("a")
    try:
        fails_later("a")
    except ValueError:
        pass
    none_later("a")
    none_later("a")
    return "ok"
""",
        ["bot:get_order", "bot:changes", "bot:fails_later", "bot:none_later"],
    )
    result = team.record()
    assert result.code == 1, result.out
    # Compared as text, because 1, 1.0 and True are equal in Python.
    assert [(m["call"], str(m["args"])) for m in result.mocks()] == [
        ("tool:get_order", "{'order_id': '1'}"),
        ("tool:get_order", "{'order_id': 1}"),
        ("tool:get_order", "{'order_id': 1.0}"),
        ("tool:get_order", "{'order_id': True}"),
    ]
    assert [w["calls"] for w in result.test["written"]] == [2, 1, 1, 1]
    assert {(m["call"], m["code"]) for m in result.manual()} == {
        ("tool:changes", "nondeterministic"),
        ("tool:fails_later", "nondeterministic"),
        ("tool:none_later", "nondeterministic"),
    }


def test_typed_values_round_trip_and_the_rest_are_listed_through_the_command(team: Team) -> None:
    team.write(
        """
from dataclasses import dataclass
from typing import NamedTuple
import datetime
import pydantic

@dataclass
class Stock:
    sku: str
    count: int

class Point(NamedTuple):
    x: int
    y: float

class Order(pydantic.BaseModel):
    order_id: str
    total: float

class Rounded(pydantic.BaseModel):
    value: float | int

    @pydantic.field_serializer("value")
    def whole(self, value):
        return int(value)

def get_stock(sku):
    return Stock(sku, 12)

def get_point(n):
    return Point(1, 2.5)

def get_order(order_id):
    return Order(order_id=order_id, total=9.0)

def rounded(n):
    return Rounded(value=1.0)

def when(n):
    return datetime.datetime(2026, 1, 1)

def answer(question):
    values = [get_stock("a"), get_point("p"), get_order("o")]
    rounded("r")
    when("w")
    return "ok " + repr(values)
""",
        ["bot:get_stock", "bot:get_point", "bot:get_order", "bot:rounded", "bot:when"],
        tests=ONE_TEST.replace(
            '"ok"',
            "\"ok [Stock(sku='a', count=12), Point(x=1, y=2.5), Order(order_id='o', total=9.0)]\"",
        ),
    )
    result = team.record()
    assert result.code == 1, result.out
    written = ["tool:get_stock", "tool:get_point", "tool:get_order"]
    assert [m["call"] for m in result.mocks()] == written
    unsavable = {m["call"]: m["message"] for m in result.manual("unsavable")}
    assert set(unsavable) == {"tool:rounded", "tool:when"}
    assert "datetime" in unsavable["tool:when"]
    assert "value" in unsavable["tool:rounded"]

    # The mocks give back the same types, or the answer would not match.
    code, out = team.test_output()
    assert code == 0, out


def test_text_that_looks_like_scrimmages_own_is_written_as_it_was(team: Team) -> None:
    looks_like_a_fault = (
        "req_scrimmage_injected Error executing tool x [[test.fault]] [secret removed]"
    )
    team.write(
        f"""
def marker(key):
    return "{looks_like_a_fault}"

def dollars(key):
    return "cost ${{HOME}}"

def answer(question):
    marker("m")
    dollars("d")
    return "this breaks the expect rule"
""",
        ["bot:marker", "bot:dollars"],
    )
    result = team.record()
    assert result.code == 0, result.out
    (test,) = settings.load(team.out_path).tests
    assert [mock.returns for mock in test.mocks] == [looks_like_a_fault, "cost ${HOME}"]
    assert test.faults == ()
    assert any("broke a rule" in n["message"] for n in result.doc["notes"])


def test_what_a_mock_cannot_hold_is_listed_with_a_commented_skeleton(team: Team) -> None:
    team.write(
        """
def none(key):
    return {"cost": None}

def pdf(key):
    return b"%PDF-1.7"

def broken(key):
    raise RuntimeError("down")

def answer(question):
    none("n")
    pdf("p")
    for key in ("a", "b"):
        try:
            broken(key)
        except RuntimeError:
            pass
    return "ok"
""",
        ["bot:none", "bot:pdf", "bot:broken"],
    )
    result = team.record()
    assert result.code == 1, result.out
    validate(result.doc)
    assert [(m["call"], m["code"]) for m in result.manual()] == [
        ("tool:none", "null"),
        ("tool:pdf", "unsavable"),
        ("tool:broken", "raised"),
        ("tool:broken", "raised"),
    ]
    assert result.counts() == (4, 0)
    assert result.mocks() == []  # every skeleton is a comment
    text = team.out_path.read_text()
    by_function = (
        "# Build the value with a function of no arguments, named with returns_from, or leave "
        "the tool under real.\n"
        '# tool:{name} with {{"key": "{key}"}}\n'
        "# [[test.mock]]\n"
        '# call         = "tool:{name}"\n'
        '# args         = {{key = "{key}"}}\n'
        '# returns_from = "package.module:function"\n'
    )
    assert "tool:none: returns holds None, which TOML cannot write.\n" in text
    assert by_function.format(name="none", key="n") in text
    assert "tool:pdf: returns: a bytes, which a mock cannot hold.\n" in text
    assert by_function.format(name="pdf", key="p") in text
    for key in ("a", "b"):
        assert (
            "# Write it by hand, or leave the tool under real.\n"
            f'# tool:broken with {{"key": "{key}"}}\n'
            "# [[test.mock]]\n"
            '# call    = "tool:broken"\n'
            f'# args    = {{key = "{key}"}}\n'
            "# returns = ...\n"
        ) in text


def test_a_skeleton_shows_arguments_only_when_they_are_exact(team: Team) -> None:
    """A secret, a long text cut short or a set would give arguments that match no call."""
    team.write(
        f"""
def none(key):
    return {{"cost": None}}

def login(password):
    return {{"cost": None}}

def answer(question):
    none("exact")
    none("{SK}")
    none("{JWT}")
    none("https://x.acme/p?token=abc123")
    none("x" * 300)
    none({{1, 2}})
    login("hunter2-plain")
    return "ok"
""",
        ["bot:none", "bot:login"],
    )
    result = team.record()
    assert result.code == 1, result.out
    assert sum(m["calls"] for m in result.manual()) == 7
    text = team.out_path.read_text()
    argument_lines = [line for line in text.splitlines() if line.startswith("# args")]
    assert argument_lines == ['# args         = {key = "exact"}']
    for secret in (SK, JWT, "abc123", "hunter2-plain"):
        assert secret not in text


# Secrets and credentials.


def test_a_credential_reply_is_never_written_in_its_own_mock_or_a_tools(team: Team) -> None:
    team.service.json("/oauth2/token", {"access_token": "live-token-value"})
    team.service.json("/v1/secret/data/db", {"password": "hunter2"})
    team.service.json("/orders/1", {"id": 1})
    team.service.routes["/png"] = PNG_REPLY
    team.write(
        """
def get_token():
    return httpx.post(SERVICE + "/oauth2/token", timeout=30, json={}).json()["access_token"]

def order(order_id):
    get_token()
    http_get("/v1/secret/data/db")
    return http_get(f"/orders/{order_id}").json()

def connect(name):
    token = get_token()
    http_get("/png")
    return {"db_pw": token}

def answer(question):
    order("1")
    connect("x")
    return "ok"
""",
        ["bot:order", "bot:connect"],
        ("tool:order", "tool:connect", "http:localhost POST /oauth2/token"),
    )
    result = team.record()
    assert result.code == 1, result.out
    # connect gets no mock although /png cannot be written, as its result holds the token.
    assert [(m["call"], m.get("path")) for m in result.mocks()] == [("http:localhost", "/orders/1")]
    skipped = {s["path"] for s in result.skipped("credential")}
    assert skipped == {"/oauth2/token", "/v1/secret/data/db"}
    assert [(m["path"], m["code"]) for m in result.manual()] == [("/png", "binary")]
    assert result.counts() == (2, 1)
    written = team.out_path.read_text() + result.out
    assert "live-token-value" not in written and "hunter2" not in written


def test_no_tool_above_a_forbidden_call_gets_a_mock(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    team.service.json("/data", {"x": 1})
    team.service.routes["/down"] = DOWN_REPLY
    team.service.json("/secret", {"password": "hunter2", "v": None})
    many(
        team,
        fake_openai,
        """
def inner(kind):
    if kind == "model":
        ask_model()
        http_get("/data")
    else:
        http_get(kind)
    return {"inner": "done"}

def outer(kind):
    return inner(kind)

def answer(question):
    for kind in ("model", "/down", "/secret"):
        outer(kind)
    return "ok"
""",
        ["bot:inner", "bot:outer"],
    )
    result = team.record()
    assert result.code == 1, result.out
    assert [(m["call"], m.get("path")) for m in result.mocks()] == [("http:localhost", "/data")]
    assert {(m["call"], m["code"]) for m in result.manual()} == {
        ("tool:inner", "model_inside"),
        ("tool:outer", "model_inside"),
        ("http:localhost", "status"),
        ("http:localhost", "secret_changed_shape"),
    }
    assert "hunter2" not in team.out_path.read_text()


def test_a_secret_in_json_text_or_a_request_body_is_never_written(team: Team) -> None:
    password_text = json.dumps({"password": "hunter2"})
    team.service.json("/in_dict", {"body": password_text})
    team.service.json("/in_list", [password_text, "plain"])
    team.service.routes["/save"] = DOWN_REPLY
    team.write(
        """
PASSWORD_TEXT = json.dumps({"password": "hunter2"})

def returned(name):
    return PASSWORD_TEXT

def argument(text):
    return "seen"

def in_dict(name):
    http_get("/in_dict")
    return "seen"

def in_list(name):
    http_get("/in_list")
    return "seen"

def save(name):
    body = {"password": "hunter2", "note": "private words"}
    httpx.post(SERVICE + "/save", json=body, timeout=30)

def no_secret(name):
    return json.dumps({"v": 1})

def answer(question):
    argument(PASSWORD_TEXT)
    for tool in (returned, in_dict, in_list, save, no_secret):
        tool("x")
    return "ok"
""",
        ["bot:returned", "bot:argument", "bot:in_dict", "bot:in_list", "bot:save", "bot:no_secret"],
        (
            "tool:returned",
            "tool:argument",
            "tool:in_dict",
            "tool:in_list",
            "tool:save",
            "tool:no_secret",
            "http:localhost POST /save",
        ),
    )
    result = team.record()
    assert result.code == 1, result.out
    assert [m["call"] for m in result.mocks()] == ["tool:no_secret"]
    listed = {m["path"] or m["call"] for m in result.manual("secret_changed_shape")}
    assert listed == {"tool:returned", "tool:argument", "/in_dict", "/in_list"}
    _, printed = team.record_text()
    for text in (team.out_path.read_text(), result.out, printed):
        assert "hunter2" not in text and "private words" not in text


def test_a_json_reply_holding_a_form_field_in_a_string_is_written_as_valid_json(
    team: Team,
) -> None:
    """Taking a secret out of the body once took the quote that ends its string too."""
    team.service.json("/cmd", {"cmd": 'curl -d "token=s3cr3t-zz" https://a.b', "n": 1})
    team.service.json("/note", {"note": "send token=", "n": 1})
    team.write(
        """
def fetch(path):
    return http_get(path).json()["n"]

def answer(question):
    fetch("/cmd")
    fetch("/note")
    return "ok"
""",
        ["bot:fetch"],
    )
    result = team.record()
    assert result.code == 0, result.out
    assert "s3cr3t-zz" not in team.out_path.read_text()
    assert {m["path"]: m["json"] for m in result.mocks()} == {
        "/cmd": {"cmd": 'curl -d "[secret removed]" https://a.b', "n": 1},
        "/note": {"note": "send token=", "n": 1},
    }


def test_a_basic_header_in_a_web_reply_or_a_tool_value_is_not_written(team: Team) -> None:
    """The header's name and value are two strings, so only a rule about the pair sees them."""
    secret = "dXNlcjpodW50ZXIy"
    team.service.json("/har", {"headers": [{"name": "Authorization", "value": f"Basic {secret}"}]})
    team.write(
        f"""
def har(name):
    http_get("/har")

def pairs(name):
    return [["Authorization", "Basic {secret}"], ["Accept", "*/*"]]

def named(name):
    return {{"name": "Proxy-Authorization", "value": "Basic {secret}"}}

def answer(question):
    for tool in (har, pairs, named):
        tool("x")
    return "ok"
""",
        ["bot:har", "bot:pairs", "bot:named"],
    )
    result = team.record()
    assert result.code == 0, result.out
    assert secret not in team.out_path.read_text()
    har, pairs, named = result.mocks()
    assert har["json"] == {"headers": [{"name": "Authorization", "value": "[secret removed]"}]}
    assert pairs["returns"] == [["Authorization", "[secret removed]"], ["Accept", "*/*"]]
    assert named["returns"] == {"name": "Proxy-Authorization", "value": "[secret removed]"}


# Mocks already in the team's file.


def test_the_teams_mock_wins_and_refresh_records_a_label_again(team: Team) -> None:
    team.write(
        """
def refund(order_id):
    raise RuntimeError("a real refund must never run")

def get_order(order_id):
    return {"id": order_id, "real": True}

def answer(question):
    refund("1")
    get_order("1")
    return "ok"
""",
        ["bot:refund", "bot:get_order"],
        ("tool:get_order",),
        tests=(
            ONE_TEST + '[[test.mock]]\ncall = "tool:refund"\nreturns = "refunded"\n\n'
            '[[test.mock]]\ncall = "tool:get_order"\nreturns = {id = "old"}\n'
        ),
    )
    refund, get_order = (
        {"call": "tool:refund", "mock": 1},
        {"call": "tool:get_order", "mock": 2},
    )
    result = team.record()
    assert result.code == 0, result.out
    assert result.test["kept"] == [refund, get_order] and result.test["written"] == []

    result = team.record("--refresh", "tool:get_order")
    assert result.code == 0, result.out
    assert result.test["kept"] == [refund]
    assert [w["call"] for w in result.test["written"]] == ["tool:get_order"]
    kept, refreshed = result.mocks()
    assert kept == {"call": "tool:refund", "returns": "refunded"}
    assert refreshed["call"] == "tool:get_order"
    assert refreshed["returns"] == {"id": "1", "real": True}
    assert any("replaced" in n["message"] for n in result.doc["notes"])


INVOICE_BOT = """
def pdf():
    return b"%PDF-1.7 built"

def get_invoice(invoice_id):
    return b"%PDF-1.7 real " + invoice_id.encode()

def answer(question):
    get_invoice("INV-7")
    get_invoice("INV-8")
    return "ok"
"""
INVOICE_MOCK = '[[test.mock]]\ncall = "tool:get_invoice"\n'


def test_refresh_refuses_a_returns_from_mock_that_answers_every_call(team: Team) -> None:
    other_test = ONE_TEST.replace('"t"', '"u"')
    team.write(
        INVOICE_BOT,
        ["bot:get_invoice"],
        tests=(
            f'{ONE_TEST}{INVOICE_MOCK}returns = "by hand"\n'
            f'{other_test}{INVOICE_MOCK}args = {{invoice_id = "INV-8"}}\nreturns = "by hand"\n'
            f'{INVOICE_MOCK}returns_from = "bot:pdf"\n'
        ),
    )
    result = team.record("--refresh", "tool:get_invoice")
    assert result.code == 2, result.out
    message = result.doc["mistakes"][0]["message"]
    assert "a returns_from mock with no args answers every call" in message
    assert team.run_files == [] and not team.out_path.exists()

    # The test named t has no such mock, so it can be refreshed alone.
    result = team.record("--refresh", "tool:get_invoice", "--test", "t")
    assert result.doc["mistakes"] == [] and len(team.run_files) == 1


def test_refresh_keeps_a_returns_from_mock_with_args_and_records_the_rest(team: Team) -> None:
    kept = f'{INVOICE_MOCK}args = {{invoice_id = "INV-7"}}\nreturns_from = "bot:pdf"\n'
    team.write(INVOICE_BOT, ["bot:get_invoice"], tests=ONE_TEST + kept)
    result = team.record("--refresh", "tool:get_invoice")
    assert result.code == 1, result.out  # the bytes of INV-8 cannot be written
    assert result.test["kept"] == [{"call": "tool:get_invoice", "mock": 1}]
    assert result.test["written"] == []
    (sets,) = result.test["argument_sets"]
    assert (sets["call"], sets["seen"], sets["written"]) == ("tool:get_invoice", 1, 0)
    assert result.mocks() == [
        {
            "call": "tool:get_invoice",
            "args": {"invoice_id": "INV-7"},
            "returns_from": "bot:pdf",
        }
    ]


def test_record_under_a_wildcard_refuses_a_miss_and_writes_nothing_for_it(team: Team) -> None:
    recorded = (
        '[[test.mock]]\ncall = "tool:get_order"\nrecorded = true\nargs = {order_id = "5678"}\n'
        'returns = "shipped"\n'
    )
    team.write(ORDER_BOT, ["bot:get_order"], ("tool:*",), tests=ONE_TEST + recorded)
    result = team.record()
    assert result.test["written"] == []
    (refused,) = result.manual()
    assert refused["code"] == "refused" and "5678" not in refused["message"]
    assert "mock_misses" not in result.doc


def test_rerecording_a_recorded_file_adds_only_unseen_argument_sets(team: Team) -> None:
    team.write(ORDER_BOT, ["bot:get_order"])
    result = team.record()
    assert result.code == 0, result.out
    note = "tool:get_order is under real and now has a mock with args"
    assert any(note in n["message"] for n in result.doc["notes"])

    bot = team.root / "bot.py"
    bot.write_text(bot.read_text().replace('get_order("1")', 'get_order("1"); get_order("2")'))
    code, out, _ = team.run_command("record", team.out_path, "--json")
    assert code == 0, out
    second_path = team.root / "scrimmage.recorded.recorded.toml"
    assert json.loads(out)["out"] == str(second_path)
    (test,) = tomllib.loads(second_path.read_text())["test"]
    assert [m["args"] for m in test["mock"]] == [{"order_id": "1"}, {"order_id": "2"}]


# When nothing is written, and an earlier file is kept.


def test_an_existing_output_is_replaced_only_if_record_wrote_it(team: Team) -> None:
    team.write(ORDER_BOT, ["bot:get_order"])
    team.out_path.write_text("# my own notes, kept by hand\n")
    result = team.record()
    assert result.code == 2 and result.doc["out"] is None, result.out
    assert team.out_path.read_text() == "# my own notes, kept by hand\n"
    assert any("did not write it" in m["message"] for m in result.doc["mistakes"])

    team.out_path.unlink()
    result = team.record()
    assert result.code == 0, result.out
    earlier = team.out_path.read_text()

    # A record with no mocks would only lose the earlier ones.
    bot = team.root / "bot.py"
    bot.write_text(bot.read_text().replace('get_order("1")', "pass"))
    result = team.record()
    assert result.doc["out"] is None and team.out_path.read_text() == earlier, result.out
    assert any("kept as it was" in n["message"] for n in result.doc["notes"])


def test_a_layout_record_cannot_extend_writes_nothing_and_prints_the_mocks(team: Team) -> None:
    inline_mocks = 'mock = [{call = "tool:other", returns = "x"}]\n'
    team.write(
        ORDER_BOT + "\ndef other(x):\n    return 'x'\n",
        ["bot:get_order", "bot:other"],
        tests=ONE_TEST + inline_mocks,
    )
    result = team.record()
    assert result.code == 2, result.out
    validate(result.doc)
    assert result.doc["out"] is None and not team.out_path.exists()
    assert result.counts() == (1, 0)
    assert "tool:get_order" in result.doc["mocks_text"]
    assert any("inline array" in m["message"] for m in result.doc["mistakes"])
    code, out = team.record_text()
    assert code == 2 and '[[test.mock]]\ncall     = "tool:get_order"' in out


@pytest.mark.parametrize(
    ("module", "function"), [(difflib, "unified_diff"), (recording, "write_atomically")]
)
def test_a_failure_while_the_file_is_written_is_exit_3_and_writes_nothing(
    team: Team, monkeypatch: pytest.MonkeyPatch, module: Any, function: str
) -> None:
    team.write(ORDER_BOT, ["bot:get_order"])

    def broken(*args: object, **kwargs: object) -> None:
        raise toml_write.WriterBug("no read back")

    monkeypatch.setattr(module, function, broken)
    result = team.record()
    assert result.code == 3, result.out
    assert result.doc["out"] is None and not team.out_path.exists()
    assert any("nothing was written" in i["message"] for i in result.doc["infra"])


def test_a_stop_signal_writes_nothing_and_exits_3(team: Team, signals_kept: None) -> None:
    marker = team.root / "agent-started"
    team.write(
        f"""
import time

def slow(key):
    open({str(marker)!r}, "w").close()
    time.sleep(120)

def answer(question):
    slow("x")
    return "ok"
""",
        ["bot:slow"],
        agent_extra="run_timeout = 120\n",
    )

    def stop_once_the_agent_runs() -> None:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGTERM)

    stopper = threading.Thread(target=stop_once_the_agent_runs, daemon=True)
    stopper.start()
    result = team.record()
    assert not stopper.is_alive()
    assert result.code == 3 and result.doc["out"] is None, result.out
    assert not team.out_path.exists()


# Runs that do not end well.


def test_a_crashed_run_writes_what_ended_and_exits_1(team: Team) -> None:
    team.write(
        """
def read_stock(sku):
    return {"count": 3}

def broken(x):
    raise ValueError("no")

def answer(question):
    read_stock("a")
    try:
        broken("x")
    except ValueError:
        pass
    raise SystemExit(3)
""",
        ["bot:read_stock", "bot:broken"],
    )
    result = team.record()
    assert result.code == 1, result.out
    assert result.test["outcome"] == "crashed"
    assert [m["call"] for m in result.mocks()] == ["tool:read_stock"]
    (raised,) = result.manual()
    assert raised["call"] == "tool:broken" and 'do = "error"' in raised["message"]


def test_a_tool_still_going_at_the_time_limit_is_not_finished(
    team: Team, time_limit: TimeLimit
) -> None:
    marker = team.root / "in-tool"
    time_limit.at(marker.exists)
    team.write(
        f"""
import time

def slow(key):
    open({str(marker)!r}, "w").close()
    time.sleep(60)

def answer(question):
    return slow("x")
""",
        ["bot:slow"],
        agent_extra="run_timeout = 60\n",
    )
    result = team.record()
    assert result.code == 1, result.out
    assert result.test["outcome"] == "timed out"
    assert [m["code"] for m in result.manual()] == ["not_finished"]


def test_a_run_refused_partway_keeps_what_it_recorded(team: Team) -> None:
    team.write(
        """
import enum

class Reason(enum.StrEnum):
    LATE = "late"

def read_stock(sku):
    return {"count": 3}

def refund_order(reason):
    raise RuntimeError("must never run")

def answer(question):
    read_stock("a")
    refund_order(Reason.LATE)
    read_stock("b")
    return "ok"
""",
        ["bot:read_stock", "bot:refund_order"],
        ("tool:read_stock",),
    )
    result = team.record()
    assert result.code == 2, result.out
    assert [m["args"] for m in result.mocks()] == [{"sku": "a"}]
    (refused,) = result.manual()
    assert (refused["call"], refused["code"]) == ("tool:refund_order", "refused")
    assert "Mock it in the test" in refused["message"]
    assert "# args" not in team.out_path.read_text()  # an enum member is not exact in TOML
    assert any("calls after it were not seen" in n["message"] for n in result.doc["notes"])


def test_a_refusal_a_tool_swallows_still_stops_its_mock(team: Team) -> None:
    team.write(
        """
def careful(name):
    try:
        httpx.post(SERVICE + "/write", timeout=30, json={})
    except Exception:
        pass
    return {"fine": True}

def answer(question):
    careful("x")
    return "ok"
""",
        ["bot:careful"],
    )
    result = team.record()
    assert result.code == 2, result.out
    assert result.mocks() == []
    assert [m["path"] for m in result.manual("refused")] == ["/write"]
    assert team.service.requests == []


# Several runs of each test, with --runs.

MODEL_CALL = """
import fcntl
import openai

def ask_model():
    openai.OpenAI().chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}]
    )

def run_index():
    with open(os.environ["COUNTER"], "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        n = len(f.read().split())
        f.write("x\\n")
    return n
"""
STOCK_BOT = """
def get_stock(sku):
    return {"count": 3, "sku": sku}

def answer(q):
    ask_model()
    get_stock("a")
    return "ok"
"""


def many(
    team: Team,
    fake_openai: Callable[..., FakeOpenAI],
    code: str,
    tools: list[str],
    real: tuple[str, ...] | None = None,
    tests: str | None = None,
    parallel: int = 1,
) -> None:
    """Write an agent that can ask a model, so a budget can be set, and can count its runs."""
    use_model(team, fake_openai(["chat_answer"]))
    team.project.monkeypatch.setenv("COUNTER", str(team.root / "count.txt"))
    extra = f"max_cost_usd = 1.0\n{MODEL_HOST}parallel = {parallel}\nrun_timeout = 60\n"
    team.write(MODEL_CALL + code, tools, real, tests, extra)


def use_model(team: Team, model: FakeOpenAI) -> None:
    team.project.monkeypatch.setenv("OPENAI_BASE_URL", model.base_url)
    team.project.monkeypatch.setenv("OPENAI_API_KEY", "test")


def test_runs_runs_each_baseline_n_times_and_no_fault_rows(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    fault = '[[test.fault]]\ncall = "tool:get_stock"\ndo   = "error"\nwhen = "first 1"\n'
    two_tests = ONE_TEST + fault + ONE_TEST.replace('"t"', '"u"')
    many(team, fake_openai, STOCK_BOT, ["bot:get_stock"], tests=two_tests)
    result = team.record("--runs", "2")
    assert result.code == 0, result.out
    assert result.doc["numbers"]["runs"] == 2 and result.doc["numbers"]["runs_recorded"] == 4
    assert [len(test["runs"]) for test in result.doc["tests"]] == [2, 2]
    assert len(team.run_files) == 4
    for run_file in team.run_files:
        assert all("fault" not in line for line in read_lines(run_file))


def test_several_runs_give_one_mock_for_each_set_of_arguments(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    real_calls = team.root / "real-calls.txt"
    team.project.monkeypatch.setenv("REAL_CALLS", str(real_calls))
    many(
        team,
        fake_openai,
        """
def get_stock(sku):
    with open(os.environ["REAL_CALLS"], "a") as f:
        f.write("x")
    return {"count": 3, "sku": sku}

def answer(q):
    ask_model()
    if run_index() == 1:
        get_stock("sku-B")
    get_stock("sku-A")
    return "ok"
""",
        ["bot:get_stock"],
    )
    result = team.record("--runs", "3")
    assert result.code == 0, result.out
    validate(result.doc)
    assert result.err == ""
    assert [m["args"] for m in result.mocks()] == [{"sku": "sku-A"}, {"sku": "sku-B"}]
    text = team.out_path.read_text()
    assert 'tool:get_stock with {"sku": "sku-A"}, 3 calls in 3 of 3 runs.' in text
    assert 'tool:get_stock with {"sku": "sku-B"}, 1 call in 1 of 3 runs.' in text

    named = "3 runs of each of 1 test; each calls these for real: tool:get_stock"
    assert result.doc["notes"][0] == {"message": named}
    assert result.doc["numbers"] == {
        "calls_seen": 4,
        "calls_written": 4,
        "runs": 3,
        "runs_recorded": 3,
        "argument_sets_seen": 2,
        "argument_sets_written": 2,
    }
    runs = result.test["runs"]
    assert [(r["calls_seen"], r["calls_written"]) for r in runs] == [(1, 1), (2, 2), (1, 1)]
    assert sum(r["cost_usd"] for r in runs) == pytest.approx(result.doc["cost_usd"])
    assert [(w["calls"], w["runs"]) for w in result.test["written"]] == [(3, 3), (1, 1)]
    assert result.test["argument_sets"] == [
        {
            "call": "tool:get_stock",
            "seen": 2,
            "written": 2,
            "sets": [
                {"runs": 3, "mock": 1, "code": None},
                {"runs": 1, "mock": 2, "code": None},
            ],
        }
    ]
    assert "sku-A" not in result.out  # the JSON never holds an argument's value

    real_calls.write_text("")
    (team.root / "count.txt").write_text("x\n")  # so the test makes both calls
    code, out = team.test_output()
    assert code == 0, out
    assert real_calls.read_text() == ""


def test_record_text_prints_each_run_and_each_calls_argument_sets(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    many(
        team,
        fake_openai,
        """
def get_stock(sku):
    return {"count": 3}

def changes(key):
    return {"run": RUN}

def answer(q):
    global RUN
    ask_model()
    RUN = run_index()
    get_stock("b" if RUN == 2 else "a")
    changes("x")
    return "ok"
""",
        ["bot:get_stock", "bot:changes"],
    )
    code, out = team.record_text("--runs", "3")
    assert code == 1, out
    lines = out.splitlines()
    assert lines[0] == (
        "scrimmage record: 3 runs of each of 1 test; each calls these for real: "
        "tool:get_stock, tool:changes"
    )
    assert lines[1].startswith("scrimmage record: 1 test, 3 runs each, 3 runs; records in ")
    assert "t  3 of 3 answered  wrote 2, by hand 1" in lines
    run_line = r"^  run [123]  (run-[0-9a-f]{12})  answered  1 of 2 calls written$"
    run_ids = re.findall(run_line, out, re.MULTILINE)
    assert len(set(run_ids)) == 3
    assert "recorded 3 of 6 calls that needed a mock" in lines
    assert (
        'arguments: t: tool:get_stock: 2 sets in 3 runs: {"sku": "a"} in 2, {"sku": "b"} in 1; '
        "each has its own mock"
    ) in lines
    (by_hand,) = [line for line in lines if line.startswith("by hand:")]
    start = 'by hand: t: tool:changes with {"key": "x"}: the same call got different replies in '
    assert by_hand.startswith(start)
    assert all(run_id in by_hand for run_id in run_ids)
    assert re.search(r"^model calls cost \$[0-9.]+ of a budget of \$1, 3 runs$", out, re.MULTILINE)


def test_a_call_whose_results_differ_between_runs_gets_no_mock(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    service = team.service
    service.in_turn("/changes", (200, JSON, b"1"), (200, JSON, b"2"))
    service.in_turn("/down_first", DOWN_REPLY, OK_REPLY)
    service.in_turn("/down_later", OK_REPLY, DOWN_REPLY)
    service.in_turn("/binary_first", PNG_REPLY, OK_REPLY)
    service.in_turn("/binary_later", OK_REPLY, PNG_REPLY)
    # The first run asks these two again and gets a good reply.
    service.in_turn("/retry_down", DOWN_REPLY, OK_REPLY)
    service.in_turn("/retry_binary", PNG_REPLY, OK_REPLY)
    service.json("/before_raise", {"v": 1})
    many(
        team,
        fake_openai,
        """
PATHS = ["/changes", "/down_first", "/down_later", "/binary_first", "/binary_later",
         "/retry_down", "/retry_binary"]

def fetch(path):
    http_get(path)
    if RUN == 0 and path.startswith("/retry"):
        http_get(path)
    return "fetched"

def raises_in_one_run(result):
    http_get("/before_raise")
    if RUN == 1:
        raise RuntimeError("after the request")
    return RUN if result == "changes" else "same"

def fails_in_one_run(key):
    if RUN == 1:
        raise RuntimeError("down")
    return "found"

def steady(key):
    return "fine"

def answer(q):
    global RUN
    ask_model()
    RUN = run_index()
    for path in PATHS:
        fetch(path)
    for call in (
        lambda: raises_in_one_run("same"),
        lambda: raises_in_one_run("changes"),
        lambda: fails_in_one_run("x"),
    ):
        try:
            call()
        except RuntimeError:
            pass
    steady("x")
    return "ok"
""",
        ["bot:fetch", "bot:raises_in_one_run", "bot:fails_in_one_run", "bot:steady"],
    )
    result = team.record("--runs", "3")
    assert result.code == 1, result.out
    assert result.web_paths() == []
    # A tool stands for its request, except above an outage.
    tools = [m["args"].get("path", m["call"]) for m in result.mocks()]
    assert tools == ["/changes", "/binary_first", "/binary_later", "/retry_binary", "tool:steady"]
    differs = {m["path"] or m["call"] for m in result.manual("nondeterministic")}
    assert {"/changes", "tool:raises_in_one_run", "tool:fails_in_one_run"} <= differs


def test_a_forbidden_call_in_one_run_stops_the_tools_mock_from_every_run(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    team.service.json("/oauth2/token", {"access_token": "live-token-value"})
    many(
        team,
        fake_openai,
        """
def inner(kind):
    if RUN == 0 and kind == "model":
        ask_model()
    if RUN == 0 and kind == "credential":
        httpx.post(SERVICE + "/oauth2/token", timeout=30, json={})
    return "same"

def answer(q):
    global RUN
    ask_model()
    RUN = run_index()
    inner("model")
    inner("credential")
    return "ok"
""",
        ["bot:inner"],
        ("tool:inner", "http:localhost POST /oauth2/token"),
    )
    result = team.record("--runs", "2")
    assert result.code == 1, result.out
    assert result.mocks() == []
    assert [s["path"] for s in result.skipped("credential")] == ["/oauth2/token"]
    assert "live-token-value" not in team.out_path.read_text() + result.out
    # The run without the forbidden call is listed too, and points to the other run.
    for code, reason in (
        ("model_inside", "a call under it reached the model in another run"),
        ("nondeterministic", "a call under it made a credential request in another run"),
    ):
        messages = [m["message"] for m in result.manual(code)]
        assert any(f"{reason}; this call was made in run-" in m for m in messages), messages


def test_mocks_follow_the_order_the_runs_started_when_two_run_at_once(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    pipe = team.root / "pipe"
    os.mkfifo(pipe)
    team.project.monkeypatch.setenv("PIPE", str(pipe))
    many(
        team,
        fake_openai,
        """
def get_stock(sku):
    return {"count": 3}

def answer(q):
    ask_model()
    n = run_index()
    if n == 0:  # wait for the second run to make its call first
        open(os.environ["PIPE"], "rb").read(1)
    get_stock(os.environ["SCRIMMAGE_RUN"])
    if n == 1:
        open(os.environ["PIPE"], "wb").write(b"x")
    return "ok"
""",
        ["bot:get_stock"],
        parallel=2,
    )
    result = team.record("--runs", "2")
    assert result.code == 0, result.out
    assert [m["args"]["sku"] for m in result.mocks()] == result.run_ids()


def test_a_crash_in_one_run_is_shown_for_the_test_and_on_its_mock(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    many(
        team,
        fake_openai,
        """
def get_stock(sku):
    return {"count": 3}

def answer(q):
    ask_model()
    n = run_index()
    get_stock(f"r{n}")
    if n == 1:
        raise RuntimeError("the second run crashes after its call")
    return "ok"
""",
        ["bot:get_stock"],
    )
    result = team.record("--runs", "2")
    assert result.code == 1, result.out
    first, second = result.run_ids()
    assert (result.test["run"], result.test["outcome"]) == (second, "crashed")
    text = team.out_path.read_text()
    assert f'{first}: tool:get_stock with {{"sku": "r0"}}' in text
    assert f'{second} (crashed): tool:get_stock with {{"sku": "r1"}}' in text


def test_an_incomplete_run_writes_nothing_for_its_test_and_exits_3(
    team: Team, fake_openai: Callable[..., FakeOpenAI], monkeypatch: pytest.MonkeyPatch
) -> None:
    many(team, fake_openai, STOCK_BOT, ["bot:get_stock"])
    real_close = ControlServer.close_run
    closed: list[str] = []

    def lose_a_line_of_the_second_run(self: ControlServer, run: str) -> Any:
        state = real_close(self, run)
        closed.append(run)
        if len(closed) == 2:
            state.dropped = 1
        return state

    monkeypatch.setattr(ControlServer, "close_run", lose_a_line_of_the_second_run)
    result = team.record("--runs", "3")
    assert result.code == 3, result.out
    validate(result.doc)
    assert result.doc["out"] is None and not team.out_path.exists()
    assert result.test["outcome"] == "infrastructure error"
    assert result.test["written"] == [] and result.doc["numbers"]["calls_written"] == 0
    assert any("nothing was written" in i["message"] for i in result.doc["infra"])


def test_a_scrimmage_error_in_one_run_writes_nothing_for_its_test(
    team: Team, fake_openai: Callable[..., FakeOpenAI], monkeypatch: pytest.MonkeyPatch
) -> None:
    many(team, fake_openai, STOCK_BOT, ["bot:get_stock"])
    real_outcome = recording.tool_outcome
    seen: list[object] = []

    def fail_on_the_second_run(line: dict[str, object], folder: Path) -> recording.Outcome:
        seen.append(line)
        if len(seen) == 2:
            return recording.Listed(capture.SCRIMMAGE_ERROR, "Scrimmage failed")
        return real_outcome(line, folder)

    monkeypatch.setattr(recording, "tool_outcome", fail_on_the_second_run)
    result = team.record("--runs", "2")
    assert result.code == 3, result.out
    assert result.doc["out"] is None and not team.out_path.exists()
    assert any("a bug in Scrimmage" in i["message"] for i in result.doc["infra"])


# Refusals, the budget and other stops.


def test_a_refusal_in_one_run_stops_the_row_lists_the_call_and_writes_the_earlier_runs(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    marker = team.root / "refund-ran.txt"
    many(
        team,
        fake_openai,
        f"""
def read_stock(sku):
    return {{"count": 3}}

def refund_order(order_id):
    open({str(marker)!r}, "w").close()

def answer(q):
    ask_model()
    n = run_index()
    read_stock(f"r{{n}}")
    if n == 2:
        refund_order("1")
    return "ok"
""",
        ["bot:read_stock", "bot:refund_order"],
        ("tool:read_stock",),
    )
    result = team.record("--runs", "5")
    assert result.code == 2, result.out
    assert [m["args"]["sku"] for m in result.mocks()] == ["r0", "r1", "r2"]
    assert [m["call"] for m in result.manual("refused")] == ["tool:refund_order"]
    assert not marker.exists()
    assert result.test["not_started"] == 2 and len(result.test["runs"]) == 3
    note = "run 3 stopped at a refusal; 2 of 5 runs did not start"
    assert any(note in n["message"] for n in result.doc["notes"])


def over_budget(team: Team, model: FakeOpenAI, tests: str = ONE_TEST) -> None:
    """Write an agent whose one model call costs more than its budget."""
    use_model(team, model)
    team.write(
        """
import openai

def read_stock(sku):
    return {"count": 3}

def answer(question):
    read_stock("a")
    openai.OpenAI().chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": "a very long " * 2000}]
    )
    return "ok"
""",
        ["bot:read_stock"],
        tests=tests,
        agent_extra=f"max_cost_usd = 0.000001\n{MODEL_HOST}",
    )


def test_a_budget_stop_writes_nothing_and_keeps_the_existing_file(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    over_budget(team, fake_openai([]), ONE_TEST + ONE_TEST.replace('"t"', '"t2"'))
    header = "# Written by scrimmage record from scrimmage.toml on 2026-01-01. Review it.\n"
    earlier = header + team.toml.read_text()
    team.out_path.write_text(earlier)
    result = team.record("--runs", "3")
    assert result.code == 2, result.out
    assert result.doc["out"] is None and team.out_path.read_text() == earlier
    mistakes = [m["message"] for m in result.doc["mistakes"]]
    (line,) = [m for m in mistakes if "budget stopped" in m]
    assert "after 0 of 3 runs of t and 0 of 3 of t2" in line and "nothing was written" in line
    assert not any("rows without runs" in m for m in mistakes)


def test_a_budget_stop_with_one_run_writes_nothing(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    over_budget(team, fake_openai([]))
    result = team.record()
    assert result.code == 2, result.out
    assert result.test["outcome"] in ("budget reached", "not reserved")
    assert result.doc["out"] is None and not team.out_path.exists()
    assert result.test["written"] == [] and result.doc["numbers"]["calls_written"] == 0


def test_a_budget_stop_with_an_infrastructure_error_exits_3(
    team: Team, fake_openai: Callable[..., FakeOpenAI], monkeypatch: pytest.MonkeyPatch
) -> None:
    over_budget(team, fake_openai([]))
    real_close = ControlServer.close_run

    def lose_a_line(self: ControlServer, run: str) -> Any:
        state = real_close(self, run)
        state.dropped = 1
        return state

    monkeypatch.setattr(ControlServer, "close_run", lose_a_line)
    result = team.record()
    assert result.code == 3, result.out
    assert result.doc["out"] is None and not team.out_path.exists()


def test_a_test_cut_short_by_any_stop_writes_nothing_and_says_how_many_did_not_start(
    team: Team, fake_openai: Callable[..., FakeOpenAI], monkeypatch: pytest.MonkeyPatch
) -> None:
    many(team, fake_openai, STOCK_BOT, ["bot:get_stock"])
    real_one = running.Runner.one

    def stop_after_the_first_run(self: running.Runner, row: Any) -> Any:
        result = real_one(self, row)
        if self.stopped_by is None:
            self.stopped_by = "unknown_label"
            self.cancel()
        return result

    monkeypatch.setattr(running.Runner, "one", stop_after_the_first_run)
    result = team.record("--runs", "3")
    assert result.doc["out"] is None and not team.out_path.exists()
    assert result.test["not_started"] == 2 and len(result.test["runs"]) == 1
    note = "stopped by unknown_label; 2 of 3 runs did not start"
    assert any(note in n["message"] for n in result.doc["notes"])


# Lines a real agent leaves only by chance, so these tests build them by hand.


def tool_line(
    folder: Path, call_id: int, args: str, error: str | None = None, parent: int | None = None
) -> dict[str, object]:
    """Build the line of a tool call that returned true, or that failed with this error."""

    def saved(text: str) -> dict[str, object]:
        sha = hashlib.sha256(text.encode()).hexdigest()
        (folder / "blobs").mkdir(exist_ok=True)
        (folder / "blobs" / sha).write_text(text)
        return {"sha256": sha, "bytes": len(text), "preview": text}

    line: dict[str, object] = {
        "call": "tool:t",
        "kind": "tool",
        "action": "real",
        "call_id": call_id,
        "proc": {"pid": 1},
        "args": saved(args),
    }
    if parent is not None:
        line["parent"] = parent
    if error is None:
        line["recorded"] = {"value": saved("true"), "args": saved(args)}
    else:
        line["error"] = error
    return line


def record_runs(folder: Path, *runs: list[dict[str, object]]) -> recording.TestRecord:
    """Record one test from the lines of each of its runs."""
    test = loaded(folder).tests[1]
    results = [dataclasses.replace(result_for(test), run=f"run-{i}") for i in range(len(runs))]
    recorder = recording.Recorder(test, results, folder)
    return recorder.run(list(zip(results, runs, strict=True)), [])


def test_the_same_arguments_in_another_order_are_one_call(tmp_path: Path) -> None:
    worked = tool_line(tmp_path, 1, '{"a": 1, "b": 2}')
    failed = tool_line(tmp_path, 1, '{"b": 2, "a": 1}', error="RuntimeError: down")
    found = record_runs(tmp_path, [worked], [failed])
    assert found.written == []
    assert [entry.code for entry in found.manual.values()] == ["nondeterministic"]


def test_a_call_cut_off_in_one_run_keeps_its_mock_from_another(tmp_path: Path) -> None:
    worked = tool_line(tmp_path, 1, '{"a": 1}')
    cut_off = tool_line(tmp_path, 1, '{"a": 1}', error="ScrimmageStopped: the run ended")
    found = record_runs(tmp_path, [worked], [cut_off])
    assert [written.saved.fields["args"] for written in found.written] == [{"a": 1}]
    assert [entry.code for entry in found.manual.values()] == ["not_finished"]


@pytest.mark.parametrize("tools_between", [0, 2])
def test_a_refusal_is_listed_when_the_tool_above_it_never_wrote_its_line(
    tmp_path: Path, tools_between: int
) -> None:
    """A refusal stops the run, sometimes before the outermost tool, call 1, writes its line."""
    lines = [
        tool_line(tmp_path, call_id, "{}", parent=call_id - 1)
        for call_id in range(2, 2 + tools_between)
    ]
    refused: dict[str, object] = {
        "call": "http:localhost",
        "kind": "http",
        "action": "refused",
        "call_id": 2 + tools_between,
        "parent": 1 + tools_between,
        "proc": {"pid": 1},
        "method": "POST",
        "path": "/write",
        "reason": "web_write",
        "error": "ScrimmageRefused: http:localhost POST /write can change data",
    }
    found = record_runs(tmp_path, [*lines, refused])
    assert ("refused", "/write") in {(entry.code, entry.path) for entry in found.manual.values()}
    assert found.written == []
