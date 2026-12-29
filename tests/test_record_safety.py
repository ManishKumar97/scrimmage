"""Recording only observes a call, so nothing in it may fail or change the agent's own call."""

import asyncio
import dataclasses
import decimal
import hashlib
import json
import sys
from collections.abc import Callable
from unittest.mock import AsyncMock

import pydantic
import pytest
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from fakes.openai_server import FakeOpenAI
from scrimmage import capture, mcp_gate, state
from scrimmage.redact import secret_key
from test_record import SK, Team, many, team
from test_record_lines import (
    Sink,
    expect_scrimmage_error,
    gated,
    get_dict,
    no_scrimmage_error,
    recorded_of,
    recording,
    sink,
)

__all__ = ["expect_scrimmage_error", "no_scrimmage_error", "sink", "team"]  # fixtures, used by name

NOT_UTF8 = "report-\udcff.pdf"  # a file name with a byte that is not UTF-8
BUG_IN_SCRIMMAGE = {
    "code": "scrimmage_error",
    "why": "Scrimmage failed while recording it: TypeError",
}


def list_inside_itself() -> list[object]:
    value: list[object] = []
    value.append(value)
    return value


def deeply_nested_list() -> list[object]:
    value: list[object] = []
    for _ in range(100_000):
        value = [value]
    return value


class BadRepr:
    def __repr__(self) -> str:
        raise RuntimeError("no repr")


# Tool calls.


@pytest.mark.parametrize(
    ("argument", "returns", "preview"),
    [
        pytest.param("a", NOT_UTF8, "report-\\udcff.pdf", id="result not UTF-8"),
        pytest.param(NOT_UTF8, "found", "found", id="argument not UTF-8"),
        pytest.param("a", list_inside_itself(), "as JSON: ValueError", id="list inside itself"),
        pytest.param(
            "a",
            deeply_nested_list(),
            "as JSON: RecursionError",
            id="deeply nested",
            marks=pytest.mark.needs_python(max=(3, 13), reason="3.14 can write deeper lists"),
        ),
        pytest.param("a", {1: "a", "b": 2}, "as JSON: TypeError", id="keys that do not sort"),
        pytest.param("a", {"x": BadRepr()}, "BadRepr object at 0x", id="repr fails"),
    ],
)
def test_a_value_scrimmage_cannot_write_still_reaches_the_agent(
    sink: Sink, argument: str, returns: object, preview: str
) -> None:
    def lookup(name: str) -> object:
        return returns

    recording(sink)
    assert gated(lookup)(name=argument) is returns
    (line,) = sink.calls()
    assert line["action"] == "real"
    assert preview in line["result"]["preview"]
    assert line["recorded"]["code"] == "unsavable"
    json.dumps(line, ensure_ascii=False).encode()  # the line can be sent


class Unprintable(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no message")


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (Unprintable(), "Unprintable: its message could not be read"),
        (ValueError(NOT_UTF8), "ValueError: report-\\udcff.pdf"),
    ],
)
def test_an_error_scrimmage_cannot_print_is_still_the_agents_error(
    sink: Sink, error: Exception, shown: str
) -> None:
    def lookup(name: str) -> str:
        raise error

    recording(sink)
    with pytest.raises(type(error)) as caught:
        gated(lookup)(name="a")
    assert caught.value is error
    (line,) = sink.calls()
    assert line["error"] == shown


@pytest.mark.usefixtures("expect_scrimmage_error")
@pytest.mark.parametrize("function", ["tool_value", "differ"])
def test_a_bug_in_recording_a_tool_is_reported_and_never_raised(
    sink: Sink, monkeypatch: pytest.MonkeyPatch, function: str
) -> None:
    monkeypatch.setattr(capture, function, lambda: None)  # any call to it is now a TypeError
    recording(sink)
    assert gated(get_dict)(order_id="1") == get_dict("1")
    assert recorded_of(sink, "tool:get_dict") == BUG_IN_SCRIMMAGE


@dataclasses.dataclass
class Shelf:
    """A team's type with a check of its own."""

    count: int

    def __post_init__(self) -> None:
        if self.count > 1:
            raise RuntimeError("too many")


def get_changed_shelf() -> Shelf:
    shelf = Shelf(1)
    shelf.count = 2  # so building it again fails the check
    return shelf


class Priced(pydantic.BaseModel):
    price: decimal.Decimal = pydantic.Field(allow_inf_nan=True)


def get_priced() -> Priced:
    return Priced(price=decimal.Decimal("sNaN"))  # comparing it raises


@pytest.mark.parametrize(
    ("tool", "why"),
    [
        (get_changed_shelf, "returns: a mock built from it fails with RuntimeError"),
        (get_priced, "returns.price: comparing the Decimal fails with InvalidOperation"),
    ],
)
def test_an_error_in_the_teams_own_type_is_not_reported_as_a_scrimmage_bug(
    sink: Sink, tool: Callable[[], object], why: str
) -> None:
    recording(sink)
    gated(tool)()
    assert recorded_of(sink, f"tool:{tool.__name__}") == {"code": "unsavable", "why": why}


class Ambiguous:
    """Its == gives a value that is neither true nor false, as a numpy array's does."""

    def __eq__(self, other: object) -> "Ambiguous":  # type: ignore[override]
        return self

    def __bool__(self) -> bool:
        raise ValueError("ambiguous")

    __hash__ = None  # type: ignore[assignment]


def test_a_comparison_with_no_true_or_false_answer_is_unsavable() -> None:
    with pytest.raises(capture.Unsavable, match="comparing the Ambiguous fails with ValueError"):
        capture.differ(Ambiguous(), Ambiguous(), "returns")


# MCP calls, with the gate's own recording step and no server.


def text_result(text: str, is_error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=is_error)


def call_search(
    sink: Sink, result: CallToolResult, arguments: object, session: AsyncMock | None = None
) -> object:
    """Record a call and return what the agent gets. A given session is asked for its tools."""
    run = recording(sink, real=("mcp:docs/search",))
    gate = mcp_gate.Gate(run, sink, sys.exit)
    if session is None:
        search = Tool(name="search", input_schema={"type": "object"})
        gate.learn("docs", ListToolsResult(tools=[search]))
    step = run.decide(mcp_gate.call_for("docs", "search"), {})

    async def reply() -> CallToolResult:
        return result

    keep = mcp_gate.Kept(session, arguments, pydantic.TypeAdapter(CallToolResult))
    return asyncio.run(mcp_gate.carried(gate, run, step, reply(), keep))


@pytest.mark.parametrize(
    ("text", "argument"),
    [
        pytest.param(NOT_UTF8, "a", id="result not UTF-8"),
        pytest.param("found", NOT_UTF8, id="argument not UTF-8"),
        pytest.param("found", list_inside_itself(), id="argument inside itself"),
    ],
)
def test_an_mcp_value_scrimmage_cannot_write_still_reaches_the_agent(
    sink: Sink, text: str, argument: object
) -> None:
    result = text_result(text)
    assert call_search(sink, result, {"q": argument}) is result
    (line,) = sink.calls()
    assert line["recorded"]["code"] == "unsavable"
    json.dumps(line, ensure_ascii=False).encode()  # the line can be sent


@pytest.mark.usefixtures("expect_scrimmage_error")
@pytest.mark.parametrize("function", ["mcp_value", "mcp_returns"])
def test_a_bug_in_recording_an_mcp_call_is_reported_and_never_raised(
    sink: Sink, monkeypatch: pytest.MonkeyPatch, function: str
) -> None:
    monkeypatch.setattr(capture, function, lambda: None)  # any call to it is now a TypeError
    result = text_result("found")
    assert call_search(sink, result, {"q": "a"}) is result
    assert recorded_of(sink, "mcp:docs/search") == BUG_IN_SCRIMMAGE


def test_an_error_result_sends_nothing_more_to_the_server(sink: Sink) -> None:
    session = AsyncMock()
    call_search(sink, text_result("boom", is_error=True), {"q": "a"}, session)
    session.list_tools.assert_not_called()
    assert recorded_of(sink, "mcp:docs/search")["code"] == "status"


def test_a_tool_listing_that_fails_leaves_the_call_succeeded(sink: Sink) -> None:
    session = AsyncMock()
    session.list_tools.side_effect = RuntimeError("gone")
    result = text_result("found")
    assert call_search(sink, result, {"q": "a"}, session) is result
    (line,) = sink.calls()
    assert line["error"] is None
    assert line["recorded"] == {
        "code": "unsavable",
        "why": "listing the server's tools failed: RuntimeError",
    }


def test_a_cancel_while_saving_is_raised_after_the_call_is_written_as_succeeded(
    sink: Sink,
) -> None:
    session = AsyncMock()
    session.list_tools.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        call_search(sink, text_result("found"), {"q": "a"}, session)
    (line,) = sink.calls()
    assert line["error"] is None and line["result"] is not None
    assert line["recorded"] == {"code": "unsavable", "why": "the run was cancelled"}


# Saved values.


def test_a_saved_value_over_the_size_cap_is_cut_and_marked(
    sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "BLOB_CAP", 8)
    entry = state.kept_blob(b'"0123456789"', sink)
    assert entry["cut"] is True and entry["bytes"] == 12
    assert entry["sha256"] == hashlib.sha256(b'"0123456').hexdigest()
    assert sink.blobs == {entry["sha256"]: b'"0123456'}


def test_a_value_that_could_not_be_saved_is_marked(
    sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(sha: str, data: bytes) -> bool:
        return False

    monkeypatch.setattr(sink, "put_blob", refuse)
    assert state.kept_blob(b"1", sink)["unsaved"] is True
    assert state.kept_blob(b"1", None)["unsaved"] is True


# Secrets.


def test_a_table_or_a_list_of_tables_under_a_secret_key_is_cleaned() -> None:
    cleaned, removed = capture.clean(
        {"credentials": {"value": "x"}, "passwords": [{"a": "b"}], "count": 2}
    )
    assert cleaned == {
        "credentials": {"value": "[secret removed]"},
        "passwords": [{"a": "[secret removed]"}],
        "count": 2,
    }
    assert len(removed) == 2


def test_a_secret_id_is_a_secret_and_a_session_id_is_not() -> None:
    assert secret_key("secret_id") and secret_key("SecretID")
    assert not secret_key("session_id")


def test_an_mcp_text_that_is_json_with_a_secret_is_not_saved(sink: Sink) -> None:
    call_search(sink, text_result('{"v": 1}'), {"q": "a"})
    recorded = recorded_of(sink, "mcp:docs/search")
    assert sink.saved(recorded["value"]) == '{"v": 1}'

    sink.lines.clear()
    call_search(sink, text_result('{"token": "abc"}'), {"q": "a"})
    assert recorded_of(sink, "mcp:docs/search")["code"] == "secret_changed_shape"


@pytest.mark.slow
def test_no_secret_reaches_the_file_from_any_run(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    """Each tool gives its secret in one run only, and never in the first."""
    many(
        team,
        fake_openai,
        f"""
def secret_key_name(run):
    return {{"password": "hunter2-by-name"}} if run == 2 else {{"ok": run}}

def secret_pattern(run):
    return {{"note": "key is " + {SK!r}}} if run == 1 else {{"ok": run}}

def secret_in_json_text(run):
    return {{"text": json.dumps({{"password": "hunter2-in-text"}})}} if run == 3 else {{"ok": run}}

def secret_argument(run, settings):
    return {{"ok": run}}

def answer(question):
    ask_model()
    run = run_index()
    secret_key_name(run)
    secret_pattern(run)
    secret_in_json_text(run)
    secret_argument(run, {{"password": "hunter2-argument"}} if run == 2 else {{}})
    return "ok"
""",
        [
            "bot:secret_key_name",
            "bot:secret_pattern",
            "bot:secret_in_json_text",
            "bot:secret_argument",
        ],
    )
    result = team.record("--runs", "4")
    written = team.out_path.read_text() + result.out
    assert "hunter2" not in written and SK not in written
    cleaned = {mock["call"] for mock in result.test["written"] if mock["removed"]}
    assert cleaned == {"tool:secret_key_name", "tool:secret_pattern"}
    not_written = {call["call"] for call in result.manual("secret_changed_shape")}
    assert not_written == {"tool:secret_in_json_text", "tool:secret_argument"}


@pytest.mark.slow
def test_a_credential_request_in_one_run_is_never_written(
    team: Team, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    team.service.json("/oauth2/token", {"access_token": "live-token-value"})
    many(
        team,
        fake_openai,
        """
def connect(run):
    if run == 1:
        httpx.post(SERVICE + "/oauth2/token", timeout=30, json={})
    return {"connected": True}

def answer(question):
    ask_model()
    connect(run_index())
    return "ok"
""",
        ["bot:connect"],
        ("tool:connect", "http:localhost POST /oauth2/token"),
    )
    result = team.record("--runs", "3")
    assert result.skipped("credential"), result.out
    assert "live-token-value" not in team.out_path.read_text() + result.out
    assert "/oauth2/token" not in result.web_paths()
