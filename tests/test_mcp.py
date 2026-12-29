"""The gate on MCP tools, tested by real runs against the real server in fakes/docs_server.py."""

import ast
import asyncio
import contextlib
import dataclasses
import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import time
import types
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import jsonschema
import mcp.client.session as mcp_session
import mcp.client.streamable_http as mcp_http
import pytest

import fakes
from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import changes, config, decide, labels, mcp_gate, plan, state, toml_write
from scrimmage.config import Fault, Mock
from scrimmage.errors import ConfigError, ScrimmageRefused
from scrimmage.http_gate import MCP_TRANSPORT
from scrimmage.plan import Plan

SERVER = Path(fakes.__file__).parent / "docs_server.py"
SEARCH = "mcp:docs/search"  # this tool declares an output schema
NOTE = "mcp:docs/note"  # this tool declares none


def mock(returns: str, label: str = SEARCH) -> str:
    return f'[[test.mock]]\ncall = "{label}"\nreturns = {returns}\n'


def fault(do: str, settings: str = "", label: str = SEARCH) -> str:
    return f'[[test.fault]]\ncall = "{label}"\ndo = "{do}"\nforbid = ["never said"]\n{settings}\n'


MOCK = mock('{hits = ["mocked"], total = 1}')
ERROR, EMPTY, TIMEOUT = fault("error"), fault("empty"), fault("timeout")


def settings_file(
    body: str, real: Sequence[str] = (), bot: str = "answer", agent: str = 'max_cost_usd = "none"'
) -> str:
    return (
        f'[agent]\nfunction = "acme.docs_bot:{bot}"\nruns = 1\nreal = {json.dumps(list(real))}\n'
        f'{agent}\n[[test]]\nname = "docs"\nquestion = "Find refunds"\nexpect = ["x"]\n{body}'
    )


@dataclass
class Docs:
    """Runs Acme's documents bot against the documents server, over stdio unless told otherwise."""

    project: Project
    log: Path
    web_server: subprocess.Popen[bytes] | None = None
    port: int = 0
    runs: int = 0

    def set(self, **settings: str) -> None:
        """Settings of the bot and its server, such as the tool to call."""
        for name, value in settings.items():
            self.project.monkeypatch.setenv(f"DOCS_{name.upper()}", value)

    def start_web_server(self, transport: str = "http") -> None:
        output = self.log.with_suffix(".err")
        command = [sys.executable, SERVER, transport, "docs", self.log, "ok", "0"]
        with output.open("wb") as file:
            self.web_server = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=file)
        deadline = time.monotonic() + 30
        while not (ready := re.search(r"running on http://127\.0\.0\.1:(\d+)", output.read_text())):
            if time.monotonic() > deadline:
                raise TimeoutError(output.read_text())
            time.sleep(0.02)
        self.port = int(ready.group(1))
        path = "sse" if transport == "sse" else "mcp"
        self.set(transport=transport, url=f"http://127.0.0.1:{self.port}/{path}")

    def received(self) -> list[str]:
        """Every call that really reached the server."""
        return self.log.read_text().splitlines() if self.log.exists() else []

    def listings(self) -> list[str]:
        """The page asked for by each tools/list request the server received."""
        return Path(f"{self.log}.lists").read_text().splitlines()

    def run(
        self,
        body: str = "",
        real: Sequence[str] = (),
        bot: str = "answer",
        agent: str = 'max_cost_usd = "none"',
        model: FakeOpenAI | None = None,
    ) -> Result:
        if model is not None:
            agent = 'max_cost_usd = 1\nmodel_hosts = [{host = "127.0.0.1", provider = "openai"}]'
        self.project.toml.write_text(settings_file(body, real, bot, agent))
        result = self.project.test(model)
        # Each result keeps its own records, so that a test can compare two runs.
        self.runs += 1
        folder = self.log.parent / f"records-{self.runs}"
        folder.mkdir()
        shutil.move(self.project.root / "scrimmage-runs", folder / "scrimmage-runs")
        return dataclasses.replace(result, root=folder)

    def record(self, real: Sequence[str], bot: str = "answer") -> Result:
        """A run that saves real results, as scrimmage record makes it."""
        make_plan = plan.plan_for

        def recording_plan(*args: Any) -> Plan:
            return dataclasses.replace(make_plan(*args), record=True)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(plan, "plan_for", recording_plan)
            return self.run(real=real, bot=bot)


@pytest.fixture
def docs(project: Project, tmp_path: Path) -> Iterator[Docs]:
    docs = Docs(project, tmp_path / "received.log")
    docs.set(server=str(SERVER), log=str(docs.log))
    yield docs
    if docs.web_server is not None:
        docs.web_server.kill()
        docs.web_server.wait(timeout=60)


def record_lines(result: Result, row: str = "baseline") -> list[dict[str, Any]]:
    return next(lines for lines in result.records() if lines[-1]["row"] == row)


def answer_of(result: Result, row: str = "baseline") -> str:
    return str(record_lines(result, row)[-1]["summary"]["answer"])


def calls(result: Result, row: str = "baseline") -> list[tuple[str, str]]:
    return [(line["call"], line["action"]) for line in record_lines(result, row) if "call" in line]


def call_line(result: Result, row: str = "baseline", label: str = SEARCH) -> dict[str, Any]:
    return next(line for line in record_lines(result, row) if line.get("call") == label)


def outcomes(result: Result) -> list[object]:
    return [summary["outcome"] for summary in result.summaries()]


# Mocks, real calls and refusals.


@pytest.mark.slow
def test_the_server_never_sees_a_mocked_or_faulted_call(docs: Docs) -> None:
    docs.start_web_server()
    result = docs.run(MOCK + ERROR + EMPTY + TIMEOUT)
    assert docs.received() == []
    assert "error=False" in answer_of(result)
    assert "structured={'hits': ['mocked'], 'total': 1}" in answer_of(result)
    # The web requests that carry the MCP messages leave no lines of their own.
    assert calls(result) == [(SEARCH, "mock")]
    assert "error=True" in answer_of(result, "fault 1")
    assert calls(result, "fault 1") == [(SEARCH, "fault")]
    assert call_line(result, "fault 1")["fault"]["do"] == "error"
    assert "has an output schema" in answer_of(result, "fault 2")
    assert answer_of(result, "fault 3").startswith("MCPError code=-32001")


@pytest.mark.parametrize(("transport", "label"), [("stdio", "mcp:search"), ("http", SEARCH)])
@pytest.mark.slow
def test_a_listed_tool_runs_for_real(docs: Docs, transport: str, label: str) -> None:
    if transport == "http":
        docs.start_web_server()
    result = docs.run(real=[label])
    assert result.code == 0, result.out
    assert docs.received() == ["search refunds"]
    assert calls(result) == [(SEARCH, "real")]
    assert "'hits': ['real refunds']" in answer_of(result)


@pytest.mark.slow
def test_an_unlisted_tool_is_refused_and_never_reaches_the_server(docs: Docs) -> None:
    docs.set(tool="delete_doc")
    result = docs.run()
    assert result.code == 2, result.out
    assert docs.received() == []
    assert outcomes(result) == ["refused call"]
    line = call_line(result, label="mcp:docs/delete_doc")
    assert (line["action"], line["reason"]) == ("refused", "unlisted")
    assert 'add "mcp:docs/delete_doc" to real' in result.out


@pytest.mark.slow
def test_a_read_only_hint_is_quoted_and_never_trusted(docs: Docs) -> None:
    result = docs.run()
    assert result.code == 2
    assert docs.received() == []
    assert "marks this tool as read-only, but that is only a hint" in result.out


@pytest.mark.slow
def test_a_swallowed_refusal_stops_every_later_tool_call(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_swallows_refusal")
    assert docs.received() == []
    reasons = [(x["action"], x["reason"]) for x in record_lines(result) if "action" in x]
    assert reasons == [("refused", "unlisted"), ("refused", "poisoned")]


@pytest.mark.slow
def test_a_mock_of_the_wrong_shape_fails_as_a_real_reply_does(docs: Docs) -> None:
    mocked = docs.run(mock('{hits = "not a list"}'))
    assert docs.received() == []
    docs.set(mode="wrong")
    real = docs.run(real=[SEARCH])
    assert docs.received() == ["search refunds"]
    assert answer_of(real).startswith("RuntimeError Invalid structured content")
    assert answer_of(mocked) == answer_of(real)


@pytest.mark.slow
def test_a_mocks_text_is_written_as_a_real_server_writes_it(docs: Docs) -> None:
    docs.set(mode="accent")
    real = docs.run(real=[SEARCH])
    mocked = docs.run(mock('{hits = ["réal refunds"], total = 1}'))
    assert "réal" in answer_of(real)
    assert answer_of(mocked) == answer_of(real)


@pytest.mark.slow
def test_a_tool_with_no_output_schema_gives_no_structured_content(docs: Docs) -> None:
    docs.set(tool="note")
    result = docs.run(mock("{a = 1}", NOTE) + fault("empty", label=NOTE))
    assert answer_of(result) == """error=False blocks=1 text='{\\n  "a": 1\\n}' structured=None"""
    assert answer_of(result, "fault 1") == "error=False blocks=0 text='' structured=None"


@pytest.mark.slow
def test_a_list_the_bot_edits_in_one_mock_reply_is_whole_in_the_next(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_after_editing_the_first")
    assert "first=['mocked', 'added by the bot']" in answer_of(result)
    assert "structured={'hits': ['mocked'], 'total': 1}" in answer_of(result)
    assert docs.received() == []


@pytest.mark.slow
def test_a_mock_on_a_closed_session_still_answers(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_after_close")
    assert "'hits': ['mocked']" in answer_of(result)


@pytest.mark.slow
def test_a_request_a_server_could_act_on_passes_and_leaves_a_line(docs: Docs) -> None:
    result = docs.run(bot="answer_with_reads")
    assert result.finished, result.out
    assert docs.received() == ["resources/read handbook", "prompts/get refunds"]
    assert calls(result) == [
        ("mcp:docs/resources/read", "real"),
        ("mcp:docs/prompts/get", "real"),
        ("mcp:docs/completion/complete", "real"),
        ("mcp:docs/resources/subscribe", "real"),
    ]
    line = call_line(result, label="mcp:docs/resources/read")
    assert "docs://handbook" in line["args"]["preview"]
    assert "the handbook" in line["result"]["preview"]


@pytest.mark.slow
def test_a_request_this_release_does_not_know_is_gated_not_passed(docs: Docs) -> None:
    refused = docs.run(bot="answer_unknown_request")
    assert refused.code == 2, refused.out
    assert calls(refused) == [("mcp:docs/tasks/run", "refused")]
    assert outcomes(refused) == ["refused call"]

    listed = docs.run(real=["mcp:docs/tasks/run"], bot="answer_unknown_request")
    assert calls(listed) == [("mcp:docs/tasks/run", "real")]
    # The server's own error proves that the request was sent.
    assert call_line(listed, label="mcp:docs/tasks/run")["error"].startswith("MCPError")


@pytest.mark.slow
def test_a_stdio_server_that_inherits_the_run_still_serves(docs: Docs) -> None:
    result = docs.run(real=[SEARCH], bot="answer_with_the_runs_environment")
    assert result.code == 0, result.out
    assert docs.received() == ["search refunds"]


@pytest.mark.slow
def test_the_newer_protocol_is_mocked_faulted_and_refused_the_same(docs: Docs) -> None:
    docs.start_web_server()
    result = docs.run(MOCK + ERROR, bot="answer_newer_protocol")
    assert result.code == 0, result.out
    assert answer_of(result).startswith("2026-07-28 error=False")
    assert "'hits': ['mocked']" in answer_of(result)
    assert calls(result) == [(SEARCH, "mock")]
    assert "2026-07-28 error=True" in answer_of(result, "fault 1")
    refused = docs.run(bot="answer_newer_protocol")
    assert refused.code == 2
    assert docs.received() == []


@pytest.mark.slow
def test_the_old_sse_transport_is_refused_as_a_web_write(docs: Docs) -> None:
    docs.start_web_server("sse")
    result = docs.run(MOCK, bot="answer_sse")
    assert result.code == 2, result.out
    assert docs.received() == []
    assert ("http:127.0.0.1", "refused") in calls(result)
    assert outcomes(result) == ["refused call"]


@pytest.mark.slow
def test_a_tool_the_server_lists_can_be_offered_to_the_model(
    docs: Docs, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    model = fake_openai(["docs_search", "acme_answer"])
    result = docs.run(MOCK + ERROR, bot="answer_model", model=model)
    assert result.finished, result.out
    assert docs.received() == []
    messages = [message for request in model.requests for message in request["messages"]]
    tool_results = [str(m["content"]) for m in messages if m.get("role") == "tool"]
    assert any("mocked" in text for text in tool_results)
    assert any(text.startswith("tool failed: Error executing tool search") for text in tool_results)


@pytest.mark.slow
def test_a_langchain_tool_meets_its_own_gate_first(docs: Docs) -> None:
    refused = docs.run(MOCK, bot="answer_langchain")
    assert calls(refused) == [("tool:lookup", "refused")]
    mocked = docs.run(mock('"mocked tool"', "tool:lookup"), bot="answer_langchain")
    assert calls(mocked) == [("tool:lookup", "mock")]
    listed = docs.run(MOCK, real=["tool:lookup"], bot="answer_langchain")
    assert listed.code == 0, listed.out
    assert calls(listed) == [(SEARCH, "mock"), ("tool:lookup", "real")]
    assert docs.received() == []


# Faults that replace the call.


@pytest.mark.parametrize("bot", ["answer", "answer_fastmcp"])
@pytest.mark.slow
def test_an_injected_failure_looks_like_the_real_one(docs: Docs, bot: str) -> None:
    injected = docs.run(MOCK + ERROR + EMPTY + TIMEOUT, bot=bot)
    assert injected.finished, injected.out
    assert docs.received() == []
    assert calls(injected) == [(SEARCH, "mock")]
    assert "mocked" in answer_of(injected)

    docs.set(mode="fail")
    real_error = docs.run(real=[SEARCH], bot=bot)
    docs.set(mode="empty")
    real_empty = docs.run(real=[SEARCH], bot=bot)
    docs.set(mode="slow", timeout="1")
    real_timeout = docs.run(real=[SEARCH], bot=bot)
    assert docs.received() == ["search refunds"] * 3

    assert "Error executing tool search" in answer_of(real_error)
    assert answer_of(injected, "fault 1") == answer_of(real_error)
    assert answer_of(injected, "fault 2") == answer_of(real_empty)
    assert answer_of(real_timeout).startswith("MCPError code=-32001")
    assert answer_of(injected, "fault 3") == answer_of(real_timeout)
    # A real failure is recorded, and it does not stop the test.
    assert real_timeout.finished
    line = call_line(real_timeout)
    assert line["action"] == "real" and line["error"].startswith("MCPError")


@pytest.mark.slow
def test_a_fault_counts_calls_and_a_mock_answers_the_rest(docs: Docs) -> None:
    result = docs.run(MOCK + fault("error", 'when = "first 1"'), bot="answer_twice")
    assert calls(result, "fault 1") == [(SEARCH, "fault"), (SEARCH, "mock")]
    assert call_line(result, "fault 1")["fault"] == {"do": "error", "when": "first 1", "n": 1}
    assert docs.received() == []


# Mistakes in the test file.


@pytest.mark.slow
def test_a_label_two_servers_match_stops_the_test(docs: Docs) -> None:
    later_test = '[[test]]\nname = "later"\nquestion = "x"\nexpect = ["x"]\n' + MOCK
    body = mock("{hits = [], total = 0}", "mcp:search") + fault("error", label="mcp:search")
    result = docs.run(body + later_test, bot="answer_two_servers")
    assert result.code == 2, result.out
    assert docs.received() == []
    assert "matches a tool on more than one server" in result.out
    assert "mcp:docs/search or mcp:wiki/search" in result.out
    assert call_line(result)["reason"] == "ambiguous_label"
    # Neither the fault row nor the later test ran.
    assert len(result.records()) == 1


@pytest.mark.slow
def test_a_real_label_two_servers_match_stops_the_test_too(docs: Docs) -> None:
    result = docs.run(real=["mcp:search"], bot="answer_two_servers")
    assert result.code == 2
    assert docs.received() == []


@pytest.mark.slow
def test_naming_the_server_settles_an_ambiguous_label(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_two_servers")
    assert result.code == 0, result.out
    assert calls(result) == [(SEARCH, "mock")]


@pytest.mark.slow
def test_a_tool_with_a_slash_is_not_taken_for_a_server_and_a_tool(docs: Docs) -> None:
    refused = docs.run(real=[SEARCH], bot="answer_slashed_tool")
    assert refused.code == 2, refused.out
    assert docs.received() == []
    assert calls(refused) == [("mcp:wiki/docs/search", "refused")]
    listed = docs.run(real=["mcp:wiki/docs/search"], bot="answer_slashed_tool")
    assert listed.code == 0, listed.out
    assert docs.received() == ["docs/search refunds"]


@pytest.mark.slow
def test_a_label_that_reads_two_ways_stops_the_test(docs: Docs) -> None:
    result = docs.run(real=["mcp:a/b/c"], bot="answer_two_readings")
    assert result.code == 2, result.out
    assert docs.received() == []
    assert "could mean any of the tools b/c, c" in result.out
    assert call_line(result, label="mcp:a/b/c")["reason"] == "ambiguous_label"


@pytest.mark.slow
def test_a_mock_or_a_fault_that_no_call_met_is_a_test_mistake(docs: Docs) -> None:
    unused_mock, unused_fault = mock('"x"', "mcp:docs/serach"), fault("error", label=NOTE)
    result = docs.run(MOCK + unused_mock + unused_fault)
    assert result.code == 2, result.out
    assert "no call matched the mock on mcp:docs/serach" in result.out
    assert "the fault never fired" in result.out


@pytest.mark.slow
def test_a_tool_mock_that_hides_the_faulted_mcp_call_is_a_test_mistake(docs: Docs) -> None:
    result = docs.run(
        mock('"x"', "tool:find_docs") + ERROR,
        bot="answer_through_a_tool",
        agent='max_cost_usd = "none"\ntools = ["acme.docs_bot:find_docs"]',
    )
    assert result.code == 2, result.out
    assert "mock on tool:find_docs replaces the whole tool" in result.out


# Mocks and faults on a tool the server does not list.

TYPO = "mcp:docs/serch"
SERVER_TOOLS = "its tools are chatty, delete_doc, note, search, ticket, title"


@pytest.mark.slow
def test_a_mock_on_a_tool_the_server_does_not_list_is_a_mistake_naming_its_tools(
    docs: Docs,
) -> None:
    docs.start_web_server()
    docs.set(tool="serch")
    result = docs.run(mock('"x"', TYPO))
    assert result.code == 2, result.out
    mistake = f"{TYPO} is not a tool server docs lists; {SERVER_TOOLS}. Fix the mock's call"
    assert mistake in result.out
    assert docs.received() == []


@pytest.mark.slow
def test_a_mock_works_when_the_bot_never_listed_the_tools(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_not_listed")
    assert result.code == 0, result.out
    assert "mistake" not in result.out
    assert "structured={'hits': ['mocked'], 'total': 1}" in answer_of(result)
    assert docs.listings() == ["None"]  # the gate asked for the list itself


@pytest.mark.slow
def test_the_server_is_listed_once_per_label_per_run(docs: Docs) -> None:
    docs.set(tool="serch")
    result = docs.run(mock('"x"', TYPO), bot="answer_three_times")
    assert result.code == 2, result.out
    assert answer_of(result) == " then ".join(["ScrimmageMockError"] * 3)
    mistakes = [line["mistake"] for line in record_lines(result) if line.get("call") == TYPO]
    assert len(mistakes) == 3
    assert all(SERVER_TOOLS in mistake for mistake in mistakes)
    assert docs.listings() == ["None"]


@pytest.mark.slow
def test_a_first_page_that_lacks_the_tool_is_no_mistake(docs: Docs) -> None:
    docs.set(mode="paged")
    result = docs.run(MOCK, bot="answer_not_listed")
    assert result.code == 0, result.out
    assert "mistake" not in result.out
    assert "error=False" in answer_of(result) and "mocked" in answer_of(result)
    assert docs.received() == []


@pytest.mark.slow
def test_a_fault_on_an_unlisted_tool_still_fires(docs: Docs) -> None:
    docs.set(tool="serch")
    result = docs.run(fault("error", label=TYPO), real=[TYPO], bot="answer_not_listed")
    assert calls(result, "fault 1") == [(TYPO, "fault")]
    assert "error=True" in answer_of(result, "fault 1")
    assert "mistake" not in call_line(result, "fault 1", TYPO)
    assert "is not a tool server" not in result.out


@pytest.mark.parametrize(
    ("server", "count", "message"),
    [
        (None, 0, "mcp:x is not a tool the server lists; it lists no tools"),
        ("docs", 2, "mcp:docs/x is not a tool server docs lists; its tools are t00, t01"),
        (
            "docs",
            10,
            "mcp:docs/x is not a tool server docs lists; "
            "its tools are t00, t01, t02, t03, t04, t05, t06, t07, t08, t09",
        ),
        (
            "docs",
            13,
            "mcp:docs/x is not a tool server docs lists; "
            "its tools are t00, t01, t02, t03, t04, t05, t06, t07, t08, t09 and 3 more",
        ),
    ],
)
def test_the_mistake_names_at_most_ten_tools(server: str | None, count: int, message: str) -> None:
    tools = [f"t{n:02}" for n in reversed(range(count))]
    assert mcp_gate.lacking(mcp_gate.call_for(server, "x"), server, tools) == message


# The bot's own web writes, next to the web requests that carry MCP messages.


def refused_web_writes(result: Result) -> list[str]:
    return [x["call"] for x in record_lines(result) if x.get("reason") == "web_write"]


@pytest.mark.slow
def test_the_agents_own_write_to_the_servers_host_is_still_refused(docs: Docs) -> None:
    docs.start_web_server()
    result = docs.run(MOCK, bot="answer_web_after_mcp")
    assert result.code == 2, result.out
    assert calls(result) == [(SEARCH, "mock"), ("http:127.0.0.1", "refused")]
    assert refused_web_writes(result) == ["http:127.0.0.1"]


@pytest.mark.slow
def test_a_write_after_the_connection_closed_is_still_refused(docs: Docs) -> None:
    docs.start_web_server()
    result = docs.run(bot="answer_web_after_close")
    assert result.code == 2, result.out
    assert calls(result) == [("http:127.0.0.1", "refused")]


@pytest.mark.parametrize(
    ("target", "host"),
    [
        ("http://127.0.0.1:9/mcp", "127.0.0.1"),
        ("http://127.0.0.1:{port}/orders", "127.0.0.1"),
        ("https://payments.acme.internal/refunds", "payments.acme.internal"),
    ],
    ids=["other-port", "other-path", "other-host"],
)
@pytest.mark.slow
def test_a_write_while_an_mcp_message_is_being_sent_is_refused(
    docs: Docs, target: str, host: str
) -> None:
    docs.start_web_server()
    docs.set(target=target.format(port=docs.port))
    result = docs.run(bot="answer_web_in_a_hook")
    assert f"http:{host}" in refused_web_writes(result), result.out


@pytest.mark.parametrize("callback", ["logging", "progress", "sampling"])
@pytest.mark.slow
def test_a_write_from_a_callback_is_refused(docs: Docs, callback: str) -> None:
    """The write goes to the MCP endpoint itself, the one address a leaked mark would allow."""
    docs.start_web_server()
    docs.set(target=f"http://127.0.0.1:{docs.port}/mcp", callback=callback)
    result = docs.run(real=["mcp:docs/chatty"], bot="answer_from_a_callback")
    assert "http:127.0.0.1" in refused_web_writes(result), result.out


@pytest.mark.slow
def test_a_model_call_in_a_callback_gets_its_line_and_its_budget(
    docs: Docs, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    docs.start_web_server()
    docs.set(callback="model")
    model = fake_openai(["acme_answer"])
    result = docs.run(real=["mcp:docs/chatty"], bot="answer_from_a_callback", model=model)
    assert result.code == 0, result.out
    assert len(model.requests) == 1
    line = next(x for x in record_lines(result) if x.get("kind") == "model")
    assert float(line["cost_usd"]) > 0
    assert result.summaries()[0]["cost_usd"] == line["cost_usd"]


@pytest.mark.slow
def test_a_token_request_to_the_servers_host_is_refused_unless_listed(docs: Docs) -> None:
    docs.start_web_server()
    docs.set(target=f"http://127.0.0.1:{docs.port}/orders")
    refused = docs.run(MOCK, bot="answer_with_a_token")
    assert "http:127.0.0.1" in refused_web_writes(refused)
    assert 'add "http:127.0.0.1 POST /orders" to real' in refused.out
    listed = docs.run(MOCK, real=["http:127.0.0.1 POST /orders"], bot="answer_with_a_token")
    assert listed.code == 0, listed.out
    assert ("http:127.0.0.1", "real") in calls(listed)
    assert (SEARCH, "mock") in calls(listed)


@pytest.mark.slow
def test_a_redirect_to_another_path_is_a_web_write(docs: Docs) -> None:
    docs.start_web_server()
    docs.set(url=f"http://127.0.0.1:{docs.port}/mcp/")
    result = docs.run(MOCK)
    assert "http:127.0.0.1" in refused_web_writes(result), result.out
    assert docs.received() == []


# FastMCP. Its client for several servers forwards each call, so one call meets the gate twice.

ROUTER = "mcp:MCPRouter/docs_search"


@pytest.mark.slow
def test_fastmcps_client_is_refused(docs: Docs) -> None:
    docs.start_web_server()
    docs.set(tool="delete_doc")
    result = docs.run(bot="answer_fastmcp")
    assert result.code == 2, result.out
    assert docs.received() == []
    assert outcomes(result) == ["refused call"]


@pytest.mark.slow
def test_a_forwarded_call_must_be_allowed_at_both_steps(docs: Docs) -> None:
    result = docs.run(MOCK, bot="answer_fastmcp_two_servers")
    assert result.code == 2, result.out
    assert calls(result)[0] == (ROUTER, "refused")

    result = docs.run(real=[ROUTER], bot="answer_fastmcp_two_servers")
    assert (SEARCH, "refused") in calls(result)

    result = docs.run(MOCK, real=[ROUTER], bot="answer_fastmcp_two_servers")
    assert result.code == 0, result.out
    assert call_line(result)["action"] == "mock"
    assert call_line(result, label=ROUTER)["forwarded_to"] == SEARCH
    assert docs.received() == []


# The faults append, replace and slow, which let the call happen.


@pytest.mark.slow
def test_append_and_replace_change_the_text_of_a_real_result(docs: Docs) -> None:
    docs.set(mode="two", tool="note")
    append = fault("append", 'text = "!!"', NOTE)
    replace = fault("replace", 'text = "Error: not found"', NOTE)
    replace_as_error = fault("replace", 'text = "Error: not found"\nas_error = true', NOTE)
    result = docs.run(append + replace + replace_as_error, real=[NOTE])
    assert docs.received() == ["note refunds"] * 4
    assert answer_of(result) == "error=False blocks=2 text='one two' structured=None"

    assert answer_of(result, "fault 1") == "error=False blocks=2 text='one two!!' structured=None"
    line = call_line(result, "fault 1", NOTE)
    assert (line["action"], line["under"]) == ("fault", "real")
    assert line["changed"]["parts"] == ["content[1].text"]

    replaced = "blocks=1 text='Error: not found' structured=None"
    assert answer_of(result, "fault 2") == f"error=False {replaced}"
    assert "as_error" not in call_line(result, "fault 2", NOTE)["changed"]

    assert answer_of(result, "fault 3") == f"error=True {replaced}"
    line = call_line(result, "fault 3", NOTE)
    assert line["fault"]["as_error"] is True and line["changed"]["as_error"] is True


@pytest.mark.slow
def test_append_on_a_mocked_mcp_tool(docs: Docs) -> None:
    docs.set(tool="note")
    result = docs.run(mock('"mocked note"', NOTE) + fault("append", 'text = "!!"', NOTE))
    text = "error=False blocks=1 text='mocked note{}' structured=None"
    assert answer_of(result) == text.format("")
    assert answer_of(result, "fault 1") == text.format("!!")
    line = call_line(result, "fault 1", NOTE)
    assert (line["action"], line["under"], line["mock"]) == ("fault", "mock", 0)
    assert docs.received() == []


@pytest.mark.slow
def test_replace_changes_the_text_and_the_structured_content(docs: Docs) -> None:
    replace = fault("replace", 'find = "real refunds"\ntext = \'say "hi"\'')
    result = docs.run(replace, real=[SEARCH])
    text, structured = answer_of(result, "fault 1").split("text=")[1].split(" structured=")
    changed = {"hits": ['say "hi"'], "total": 1}
    # The quotes are escaped, so the text is still JSON.
    assert json.loads(ast.literal_eval(text)) == changed
    assert ast.literal_eval(structured) == changed
    line = call_line(result, "fault 1")
    assert line["changed"]["count"] == 2
    assert line["changed"]["parts"] == ["content[0].text.hits[0]", "structuredContent.hits[0]"]
    assert line["changed"]["text"]["preview"] == 'say "hi"'
    # The record keeps what the server really sent.
    assert "real refunds" in line["result"]["preview"]
    assert "say" not in line["result"]["preview"]


@pytest.mark.slow
def test_new_text_on_a_tool_with_an_output_schema_is_a_mistake(docs: Docs) -> None:
    append = fault("append", 'text = "!!"')
    replace_as_error = fault("replace", 'text = "Error: x"\nas_error = true')
    result = docs.run(append + replace_as_error, real=[SEARCH])
    assert result.code == 2, result.out
    for row in ("fault 1", "fault 2"):
        line = call_line(result, row)
        assert (line["action"], line["under"]) == ("real", "real")
        assert "fault" not in line and "changed" not in line
        assert "declares an outputSchema" in line["mistake"]
        assert "use replace with find" in line["mistake"]
        assert answer_of(result, row) == answer_of(result)
    assert call_line(result, "fault 1")["unchanged"]["do"] == "append"


@pytest.mark.slow
def test_replace_with_find_only_in_structured_content_is_not_exercised(docs: Docs) -> None:
    docs.set(mode="wrong")  # the text is "bad" and the structured content says "not a list"
    replace = fault("replace", 'find = "not a list"\ntext = "a list"')
    result = docs.run(replace, real=[SEARCH])
    why = "find is only in structuredContent, not in content"
    line = call_line(result, "fault 1")
    assert (line["action"], line["under"]) == ("real", "real")
    assert "fault" not in line and "changed" not in line
    assert line["unchanged"] == {"do": "replace", "why": why}
    assert result.code == 2
    assert "the fault never fired in any run" in result.out
    assert f"{why} (1 of 1 calls)" in result.out
    assert answer_of(result, "fault 1") == answer_of(result)


@pytest.mark.slow
def test_a_replace_that_breaks_the_output_schema_is_a_mistake(docs: Docs) -> None:
    docs.set(tool="ticket")
    label = "mcp:docs/ticket"
    result = docs.run(fault("replace", 'find = "open"\ntext = "gone"', label), real=[label])
    assert result.code == 2, result.out
    line = call_line(result, "fault 1", label)
    assert line["action"] == "real"
    assert "fault" not in line and "changed" not in line
    assert "makes structuredContent.status 'gone'" in line["mistake"]
    assert "outputSchema does not allow at properties.status.enum" in line["mistake"]
    assert "choose text the schema accepts" in line["mistake"]
    # The bot got the real result.
    assert "error=False" in answer_of(result, "fault 1")
    assert "'status': 'open'" in answer_of(result, "fault 1")


@pytest.mark.slow
def test_an_error_result_is_not_changed(docs: Docs) -> None:
    docs.set(mode="fail")
    result = docs.run(fault("replace", 'find = "index"\ntext = "x"'), real=[SEARCH])
    assert result.code == 2
    line = call_line(result, "fault 1")
    assert line["unchanged"]["why"] == "the result is an error result"
    assert line["action"] == "real" and "fault" not in line


@pytest.mark.slow
def test_slow_runs_the_real_call_after_the_delay(docs: Docs) -> None:
    result = docs.run(fault("slow 0.4s"), real=[SEARCH])
    line = call_line(result, "fault 1")
    assert (line["action"], line["under"], line["fault"]["do"]) == ("fault", "real", "slow 0.4s")
    assert line["slowed_ms"] >= 350 and "cut_by" not in line
    assert docs.received() == ["search refunds"] * 2
    assert answer_of(result, "fault 1") == answer_of(result)


@pytest.mark.slow
def test_slow_past_the_bots_read_timeout_raises_the_librarys_timeout(docs: Docs) -> None:
    docs.set(timeout="1")
    result = docs.run(fault("slow 20s"), real=[SEARCH])
    assert answer_of(result, "fault 1").startswith("MCPError code=-32001")
    line = call_line(result, "fault 1")
    assert (line["action"], line["cut_by"]) == ("fault", "client timeout")
    assert 900 <= line["slowed_ms"] < 15000
    assert docs.received() == ["search refunds"]  # from the baseline only


@pytest.mark.slow
def test_a_call_cancelled_while_slowed_is_recorded(docs: Docs) -> None:
    result = docs.run(fault("slow 20s"), real=[SEARCH], bot="answer_with_a_deadline")
    assert answer_of(result, "fault 1") == "deadline passed, so the fallback"
    line = call_line(result, "fault 1")
    assert (line["action"], line["cut_by"]) == ("fault", "cancelled")
    assert "CancelledError" in line["error"] and line["result"] is None
    assert docs.received() == ["search refunds"]  # from the baseline only


# What the record holds.


@pytest.mark.slow
def test_arguments_and_results_are_recorded_without_secrets(docs: Docs) -> None:
    result = docs.run(real=[SEARCH], bot="answer_keeps_a_secret")
    assert result.code == 0, result.out
    assert docs.received() == [f"search token sk-{'a' * 40}"]  # the server got the real value
    line = call_line(result)
    assert "aaaaaaaa" not in json.dumps(line)
    assert "[secret removed]" in line["args"]["preview"]
    files = list(result.root.glob("scrimmage-runs/*/blobs/*"))
    assert files
    assert all(b"aaaaaaaa" not in file.read_bytes() for file in files)


def saved_value(result: Result, entry: dict[str, Any]) -> object:
    [file] = result.root.glob(f"scrimmage-runs/*/blobs/{entry['sha256']}")
    return json.loads(file.read_text())


@pytest.mark.parametrize("tool", ["search", "note"])
@pytest.mark.slow
def test_a_mock_made_from_a_recorded_result_gives_the_same_result(docs: Docs, tool: str) -> None:
    label = f"mcp:docs/{tool}"
    docs.set(tool=tool)
    real = docs.record(real=[label])
    recorded = call_line(real, label=label)["recorded"]
    assert set(recorded) == {"value", "args", "removed"}, recorded
    args = saved_value(real, recorded["args"])
    assert args == {"q": "refunds"}
    returns = saved_value(real, recorded["value"])
    saved_mock = {"call": label, "recorded": True, "args": args, "returns": returns}
    mocked = docs.run(toml_write.mock(saved_mock))
    assert docs.received() == [f"{tool} refunds"]  # from the recording only
    assert calls(mocked) == [(label, "mock")]
    assert answer_of(mocked) == answer_of(real)


@pytest.mark.slow
def test_a_result_is_recorded_when_the_bot_never_listed_the_tools(docs: Docs) -> None:
    result = docs.record(real=[SEARCH], bot="answer_not_listed")
    recorded = call_line(result)["recorded"]
    assert saved_value(result, recorded["value"]) == {"hits": ["real refunds"], "total": 1}


@pytest.mark.parametrize(("mode", "why"), [("two", "2 items"), ("image", "a image item")])
@pytest.mark.slow
def test_a_result_no_mock_can_give_is_not_saved(docs: Docs, mode: str, why: str) -> None:
    docs.set(mode=mode, tool="note")
    recorded = call_line(docs.record(real=[NOTE]), label=NOTE)["recorded"]
    assert recorded["code"] == "unsavable"
    assert why in recorded["why"]


@pytest.mark.slow
def test_an_error_result_is_not_saved(docs: Docs) -> None:
    docs.set(mode="fail")
    result = docs.record(real=[SEARCH])
    assert "error=True" in answer_of(result)
    assert call_line(result)["recorded"]["code"] == "status"


@pytest.mark.slow
def test_recording_a_tool_the_server_does_not_list_is_a_mistake(docs: Docs) -> None:
    docs.set(mode="hidden", tool="title")
    label = "mcp:docs/title"
    result = docs.record(real=[label], bot="answer_not_listed")
    assert docs.received() == ["title refunds"]
    assert result.code == 2, result.out
    assert f"{label} is not a tool server docs lists; its tools are chatty" in result.out
    recorded = call_line(result, label=label)["recorded"]
    assert recorded["code"] == "unsavable"
    assert "a mock of it would be a mistake" in recorded["why"]


# The gate without a server.


def make_run(
    real: tuple[str, ...] = (), mocks: tuple[Mock, ...] = (), faults: tuple[Fault, ...] = ()
) -> tuple[state.RunState, list[dict[str, Any]]]:
    """A run in this process, and the list its record lines go to."""
    lines: list[dict[str, Any]] = []

    class Sink:
        def put(self, line: dict[str, Any], *, keep: bool = False) -> bool:
            lines.append({**line, "keep": keep})
            return True

    return state.RunState(make_plan(real, mocks, faults), Sink(), []), lines


def make_plan(
    real: tuple[str, ...] = (), mocks: tuple[Mock, ...] = (), faults: tuple[Fault, ...] = ()
) -> Plan:
    return Plan("run-1", "t", "baseline", mocks, faults, (), real, 60.0)


def make_gate() -> tuple[mcp_gate.Gate, list[dict[str, Any]], list[str]]:
    """A gate, its record lines, and the messages it stopped the program with."""
    run, lines = make_run()
    stops: list[str] = []
    return mcp_gate.Gate(run, None, stops.append), lines, stops


SEARCH_CALL = mcp_gate.call_for("docs", "search")


def test_only_lines_of_real_calls_are_kept_when_the_queue_is_full() -> None:
    a_mock = Mock(SEARCH, "x", None)
    append = Fault(SEARCH, "append", "always", text="x")
    changed = changes.Changed({}, 1, ("content[0].text",))

    run, lines = make_run(real=(SEARCH,))
    run.finish(run.decide(SEARCH_CALL, {}))
    assert (lines[0]["action"], lines[0]["keep"]) == ("real", True)

    run, lines = make_run()
    run.finish(run.passed(mcp_gate.call_for("docs", "resources/read")))
    assert lines[0]["keep"] is True

    run, lines = make_run(real=(SEARCH,), faults=(append,))
    step = run.decide(SEARCH_CALL, {})
    run.changed(step, changed)
    run.finish(step)
    assert (lines[0]["action"], lines[0]["under"], lines[0]["keep"]) == ("fault", "real", True)

    run, lines = make_run(mocks=(a_mock,))
    run.finish(run.decide(SEARCH_CALL, {}))
    assert (lines[0]["action"], lines[0]["keep"]) == ("mock", False)

    run, lines = make_run(mocks=(a_mock,), faults=(append,))
    step = run.decide(SEARCH_CALL, {})
    run.changed(step, changed)
    run.finish(step)
    assert (lines[0]["under"], lines[0]["keep"]) == ("mock", False)


def test_a_label_a_server_made_up_is_recorded_without_secrets() -> None:
    run, lines = make_run()
    gate = mcp_gate.Gate(run, None, [].append)
    with pytest.raises(ScrimmageRefused):
        mcp_gate.decided(gate, run, mcp_gate.call_for("docs", "sk-" + "a" * 40), {})
    assert "aaaaaaaa" not in str(lines[0])


class OddReply:
    def __repr__(self) -> str:
        return "an odd reply"


class BrokenReply(OddReply):
    def model_dump(self, **_: object) -> object:
        raise ValueError


@pytest.mark.parametrize("reply", [OddReply(), BrokenReply()])
def test_a_reply_that_is_not_a_model_keeps_its_line(reply: OddReply) -> None:
    run, lines = make_run(real=(SEARCH,))
    gate = mcp_gate.Gate(run, None, [].append)

    async def send() -> OddReply:
        return reply

    step = run.decide(SEARCH_CALL, {})
    assert asyncio.run(mcp_gate.carried(gate, run, step, send())) is reply
    assert "an odd reply" in lines[0]["result"]["preview"]


def test_a_call_with_other_arguments_than_its_mock_records_why() -> None:
    a_mock = Mock("mcp:search", "x", None, args={"q": "refunds"})
    run, lines = make_run(real=(SEARCH,), mocks=(a_mock,))
    run.finish(run.decide(run.with_args(SEARCH_CALL, {"q": "returns"}), {}))
    assert (lines[0]["action"], lines[0]["keep"]) == ("real", True)
    miss = lines[0]["mock_miss"]
    assert (miss["reason"], miss["seen"]) == ("arguments", '{"q": "returns"}')
    nearest = miss["nearest"]
    assert (nearest["mock"], nearest["args"]) == (0, '{"q": "refunds"}')
    assert nearest["differs"] == ["q"]

    # Without a real entry the same call is refused, for the same reason.
    run, _ = make_run(mocks=(a_mock,))
    step = run.decide(run.with_args(SEARCH_CALL, {"q": "returns"}), {})
    assert step.decision.action == "refused"
    assert step.miss is not None and step.miss.reason == "arguments"


@pytest.mark.parametrize(
    "listing",
    [
        types.SimpleNamespace(tools=[]),
        types.SimpleNamespace(tools=None, next_cursor=None),
        types.SimpleNamespace(tools=[object()], next_cursor=None),
    ],
    ids=["no-cursor-field", "no-tools", "a-tool-with-no-name"],
)
def test_a_tool_list_the_gate_cannot_read_is_no_mistake(listing: object) -> None:
    class Session:
        server_info = None
        listed = 0

        async def list_tools(self) -> object:
            self.listed += 1
            return listing

    run, lines = make_run(mocks=(Mock(TYPO, "x", None),))
    gate = mcp_gate.Gate(run, None, [].append)
    session = Session()
    for _ in range(2):
        step = run.decide(run.with_args(mcp_gate.call_for("docs", "serch"), {}), {})
        reply = asyncio.run(mcp_gate.mock_reply(gate, run, step, session))
        assert reply["content"] == [{"type": "text", "text": "x"}]
        run.finish(step)
    assert session.listed == 1
    assert len(lines) == 2
    assert not any("mistake" in line for line in lines)


def test_an_output_schema_the_server_drops_is_forgotten() -> None:
    class Listing:
        def __init__(self, tool: dict[str, object]) -> None:
            self.tool = tool

        def model_dump(self, **_: object) -> dict[str, object]:
            return {"tools": [self.tool]}

    gate, _, _ = make_gate()
    gate.learn("docs", Listing({"name": "search", "outputSchema": {"type": "object"}}))
    assert SEARCH in gate.shaped
    gate.learn("docs", Listing({"name": "search"}))
    assert SEARCH not in gate.shaped


class Session:
    """A session with the given output schema validator."""

    def __init__(self, validator: Any) -> None:
        self._output_schema_validator = validator


def gate_with_schema() -> mcp_gate.Gate:
    gate, _, _ = make_gate()
    gate.schemas[SEARCH] = {"type": "object"}
    return gate


def test_a_schema_that_cannot_be_checked_does_not_fire_the_fault() -> None:
    def bad_schema(name: str, schema: Any) -> Any:
        raise RuntimeError("invalid schema")

    class FailingValidator:
        def iter_errors(self, instance: Any) -> Any:
            raise ValueError("boom")

    result = {"structuredContent": {"a": "b"}}
    sessions = [object(), Session(bad_schema), Session(lambda name, schema: FailingValidator())]
    for session in sessions:
        problem = mcp_gate.schema_problem(session, gate_with_schema(), SEARCH, "search", result)
        assert problem is mcp_gate.UNCHECKED
    assert mcp_gate.UNCHECKED.mistake is False and mcp_gate.UNCHECKED.kind == "data"
    # With no schema there is nothing to check.
    gate, _, _ = make_gate()
    assert mcp_gate.schema_problem(object(), gate, SEARCH, "search", result) is None


def test_a_missing_jsonschema_module_does_not_hide_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Error:
        absolute_schema_path: ClassVar[list[str]] = ["properties", "status", "enum"]
        json_path: ClassVar[str] = "$.status"
        instance: ClassVar[str] = "gone"

    class Validator:
        def iter_errors(self, instance: Any) -> Any:
            return [Error()]

    monkeypatch.delitem(sys.modules, "jsonschema.exceptions", raising=False)
    session = Session(lambda name, schema: Validator())
    result = {"structuredContent": {}}
    problem = mcp_gate.schema_problem(session, gate_with_schema(), SEARCH, "search", result)
    assert isinstance(problem, str) and "properties.status.enum" in problem


# A version of the mcp library that changed.


def library(**session: Any) -> types.ModuleType:
    """A stand-in for mcp.client.session, as a later version might look."""

    async def send_request(
        self: Any,
        request: Any,
        result_type: Any,
        request_read_timeout_seconds: Any = None,
        metadata: Any = None,
        progress_callback: Any = None,
    ) -> Any:
        del request_read_timeout_seconds, progress_callback
        return await self._dispatcher.send_raw_request(request)

    async def call_tool(self: Any) -> Any:
        return await self.send_request()

    module = types.ModuleType("mcp.client.session")
    fields = {
        "send_request": send_request,
        "call_tool": call_tool,
        "server_info": None,
        "list_tools": None,
        **session,
    }
    module.ClientSession = type("ClientSession", (), fields)  # type: ignore[attr-defined]
    module.types = types.SimpleNamespace(REQUEST_TIMEOUT=-32001)  # type: ignore[attr-defined]
    module.MCPError = RuntimeError  # type: ignore[attr-defined]
    return module


def test_the_installed_library_has_what_the_gate_relies_on() -> None:
    assert mcp_gate.gatable(mcp_session)
    assert mcp_gate.web_gatable(mcp_http)
    assert mcp_gate.version() == (2, 3)


async def other_arguments(self: Any, request: Any, result_type: Any, *args: Any) -> Any:
    return await self._dispatcher.send_raw_request(request)


async def sends_without_the_dispatcher(
    self: Any,
    request: Any,
    result_type: Any,
    request_read_timeout_seconds: Any = None,
    metadata: Any = None,
    progress_callback: Any = None,
) -> Any:
    del request_read_timeout_seconds, progress_callback
    return await self._transport.write(request)


async def calls_without_send_request(self: Any) -> Any:
    return await self._dispatcher.send_raw_request("tools/call")


@pytest.mark.parametrize(
    "change",
    [
        {"send_request": other_arguments},
        {"send_request": sends_without_the_dispatcher},
        {"call_tool": calls_without_send_request},
    ],
)
def test_a_changed_library_stops_the_program(change: dict[str, Any]) -> None:
    module = library(**change)
    gate, lines, stops = make_gate()
    mcp_gate.patch(module, gate)
    assert "does not have the functions Scrimmage gates" in stops[0]
    assert lines[0]["notice"] == "structure"
    assert not hasattr(module.ClientSession.send_request, mcp_gate.GATED)


@pytest.mark.parametrize(
    "name",
    [
        "send_request",
        "call_tool",
        "server_info",
        "list_tools",
        "ClientSession",
        "MCPError",
        "types",
    ],
)
def test_a_library_that_lost_a_name_the_gate_uses_cannot_be_gated(name: str) -> None:
    module = library()
    delattr(module if hasattr(module, name) else module.ClientSession, name)
    assert not mcp_gate.gatable(module)


def test_a_changed_transport_stops_the_program() -> None:
    gate, _, stops = make_gate()
    mcp_gate.patch_transport(types.ModuleType("mcp.client.streamable_http"), gate)
    assert stops


@pytest.mark.slow
def test_mcp_1_stops_a_program_that_only_imports_it(docs: Docs) -> None:
    bot = "def answer(question):\n    import mcp.client.session\n    return 'ran'\n"
    files = {
        "mcp/__init__.py": "",
        "mcp/client/__init__.py": "",
        "mcp/client/session.py": "class ClientSession:\n    pass\n",
        "mcp-1.30.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: mcp\nVersion: 1.30.0\n",
        "acme/docs_bot.py": bot,
    }
    for name, text in files.items():
        path = docs.project.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    result = docs.run()
    assert result.code == 3, result.out + result.err
    assert result.summaries()[0]["answer"] is None
    assert "mcp 1.30 does not have the functions Scrimmage gates" in result.out
    assert "Scrimmage supports mcp 2.x, tested with 2.3" in result.out
    assert "even if it never calls an MCP tool" in result.out
    assert "Install mcp 2.x in the test environment" in result.out


def test_a_newer_version_warns_and_a_tested_one_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    module = library()
    gate, lines, stops = make_gate()
    monkeypatch.setattr(mcp_gate, "version", lambda: (9, 0))
    mcp_gate.patch(module, gate)
    assert stops == []
    assert lines[0]["notice"] == "newer_version"
    assert "mcp 9.0 is newer" in lines[0]["message"]

    # A second patch does not wrap the function twice.
    gated = module.ClientSession.send_request
    mcp_gate.patch(module, gate)
    assert module.ClientSession.send_request is gated

    monkeypatch.setattr(mcp_gate, "version", lambda: (2, 3))
    lines.clear()
    mcp_gate.patch(library(), gate)
    assert lines == []


def test_a_version_that_cannot_be_read_is_no_version(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    for read_version in (missing, lambda name: "weird"):
        monkeypatch.setattr(importlib.metadata, "version", read_version)
        assert mcp_gate.version() is None


def test_with_no_run_the_gate_only_passes_the_call_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Dispatcher:
        async def send_raw_request(self, request: str) -> str:
            return f"sent {request}"

    module = library()
    gate, _, _ = make_gate()
    mcp_gate.patch(module, gate)
    session = module.ClientSession()
    session._dispatcher = Dispatcher()
    monkeypatch.setattr(mcp_gate, "current", lambda: None)
    assert asyncio.run(session.send_request("tools/call", None)) == "sent tools/call"


# The mark that keeps the transport's own web requests off the web gate.

URL = "http://Docs.Acme.Internal:8000/mcp"
ENDPOINT = ("http", "docs.acme.internal", 8000, "/mcp")


def transport_library(marks: list[object]) -> types.ModuleType:
    """A stand-in for mcp.client.streamable_http that notes the mark during each send."""

    def send(client: str) -> None:
        marks.append(MCP_TRANSPORT.get())
        if client == "broken":
            raise OSError("down")

    @contextlib.asynccontextmanager
    async def stream_within_origin(client: str, method: str, url: str) -> AsyncIterator[str]:
        send(client)
        yield "reply"

    @contextlib.asynccontextmanager
    async def sse_within_origin(client: str, url: str) -> AsyncIterator[str]:
        send(client)
        yield "events"

    async def request_within_origin(client: str, method: str, url: str) -> str:
        send(client)
        return "reply"

    module = types.ModuleType("mcp.client.streamable_http")
    module.stream_within_origin = stream_within_origin  # type: ignore[attr-defined]
    module.sse_within_origin = sse_within_origin  # type: ignore[attr-defined]
    module.request_within_origin = request_within_origin  # type: ignore[attr-defined]
    module.httpx2 = mcp_http.httpx2  # type: ignore[attr-defined]
    return module


def test_the_mark_lasts_for_the_send_and_not_for_the_reply() -> None:
    marks: list[object] = []
    module = transport_library(marks)
    gate, _, _ = make_gate()
    mcp_gate.patch_transport(module, gate)
    gated = module.request_within_origin
    mcp_gate.patch_transport(module, gate)
    assert module.request_within_origin is gated  # not wrapped twice

    async def send_all() -> None:
        async with module.stream_within_origin("client", "POST", URL) as reply:
            assert reply == "reply"
            assert MCP_TRANSPORT.get() is None
        async with module.sse_within_origin("client", URL):
            assert MCP_TRANSPORT.get() is None
        assert await module.request_within_origin("client", "DELETE", URL) == "reply"
        assert MCP_TRANSPORT.get() is None

    asyncio.run(send_all())
    assert marks == [ENDPOINT, ENDPOINT, ENDPOINT]


def test_a_send_that_fails_leaves_no_mark() -> None:
    module = transport_library([])
    gate, _, _ = make_gate()
    mcp_gate.patch_transport(module, gate)

    async def send_all() -> None:
        with pytest.raises(OSError, match="down"):
            async with module.stream_within_origin("broken", "POST", URL):
                pass
        assert MCP_TRANSPORT.get() is None
        with pytest.raises(OSError, match="down"):
            await module.request_within_origin("broken", "DELETE", URL)
        assert MCP_TRANSPORT.get() is None

    asyncio.run(send_all())


# Labels and settings.


@pytest.mark.parametrize(
    "label", ["mcp:search", "mcp:docs/search", "mcp:io.acme/docs/search", "mcp:My Docs/search"]
)
def test_a_good_label_is_kept_as_it_is(label: str) -> None:
    assert labels.check(label, "x") == label
    assert labels.check(label, "x", pattern=True) == label


@pytest.mark.parametrize(
    "label",
    ["mcp", "mcp:", "mcp:*", "mcp:docs/*", "mcp:/search", "mcp:docs/", "mcp: x", "mcp:a\nb"],
)
def test_a_bad_label_is_rejected_with_a_pointer(label: str) -> None:
    with pytest.raises(ConfigError, match=r"/scrimmage/configuration/"):
        labels.check(label, "x", pattern=True)


@pytest.mark.parametrize(
    ("server", "tool", "label", "short_label"),
    [
        ("docs", "search", "mcp:docs/search", "mcp:search"),
        (None, "search", "mcp:search", "mcp:search"),
        # A slash would read as a server and a tool.
        ("wiki", "docs/search", "mcp:wiki/docs/search", None),
        (None, "docs/search", "mcp:/docs/search", None),
    ],
)
def test_the_labels_of_a_tool(
    server: str | None, tool: str, label: str, short_label: str | None
) -> None:
    call = mcp_gate.call_for(server, tool)
    assert (call.label, call.short) == (label, short_label)


def test_a_short_label_names_the_tool_on_any_server() -> None:
    short = "mcp:search"
    mocked = make_plan(mocks=(Mock(short, "x", None),))
    assert decide.decide(SEARCH_CALL, mocked, []).action == "mock"
    faulted = make_plan(faults=(Fault(short, "error", "always"),))
    assert decide.decide(SEARCH_CALL, faulted, [1]).action == "fault"
    assert decide.decide(SEARCH_CALL, make_plan(real=(short,)), []).action == "real"


def test_a_label_with_a_server_names_the_tool_on_that_server_only() -> None:
    other_server = make_plan(real=("mcp:wiki/search",))
    assert decide.decide(SEARCH_CALL, other_server, []).reason == "unlisted"
    unnamed_server = mcp_gate.call_for(None, "search")
    assert decide.decide(unnamed_server, make_plan(real=(SEARCH,)), []).reason == "unlisted"


def test_a_plan_with_mcp_entries_fits_the_schema_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "scrimmage.toml"
    path.write_text(settings_file(MOCK + EMPTY, real=["mcp:note", SEARCH]))
    loaded = config.load(path)
    fault_row = plan.rows(loaded)[1]
    made = plan.plan_for(loaded, fault_row, "run-1").to_json()
    schema = json.loads((Path(plan.__file__).parent / "schemas" / "plan.v1.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(made)
    assert Plan.from_json(made).to_json() == made
