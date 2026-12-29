"""Faults on LangChain tools that return a ToolMessage or a Command instead of plain text."""

import json
import warnings
from collections.abc import Callable
from typing import Any

import pytest

with warnings.catch_warnings():
    # Importing langsmith on Python 3.14 gives this warning.
    warnings.filterwarnings(
        "ignore", message="'asyncio.iscoroutinefunction' is deprecated", category=DeprecationWarning
    )
    from langchain_anthropic.chat_models import _format_messages
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.tools import StructuredTool, ToolException
    from langchain_openai.chat_models.base import _convert_message_to_dict
    from langgraph.types import Command

from conftest import Project
from scrimmage import langchain_gate, state, tool_gate
from scrimmage.config import Fault, Mock
from scrimmage.errors import ScrimmageMockError
from scrimmage.plan import Plan
from test_langgraph import REAL_LINE, STOCK_MOCK, Fake, graph, row, summary

NOT_FOUND = "Error: File '/app/config.yaml' not found"
REPLIES = ["acme_check_inventory", "acme_get_stock", "acme_answer"]
CALL = {"name": "read_file", "args": {"path": "/a"}, "id": "c1", "type": "tool_call"}
REPLACE = Fault("tool:read_file", "replace", "always", text=NOT_FOUND)
REPLACE_AS_ERROR = Fault("tool:read_file", "replace", "always", text=NOT_FOUND, as_error=True)
APPEND = Fault("tool:read_file", "append", "always", text=" (stale)")
EMPTY = Fault("tool:read_file", "empty", "always")

Line = dict[str, Any]
CallTool = Callable[..., tuple[Any, list[Line]]]


class Lines:
    """Keeps the record lines of a run in memory."""

    def __init__(self) -> None:
        self.lines: list[Line] = []

    def put(self, line: Line, *, keep: bool = False) -> bool:
        self.lines.append(line)
        return True


@pytest.fixture
def call_tool(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Call a read_file tool through LangChain and return its result and the record lines."""
    gated = langchain_gate.gate(StructuredTool._run, ToolException)
    monkeypatch.setattr(StructuredTool, "_run", gated)

    def call(
        returns: object,
        fault: Fault | None = None,
        *,
        declared: object = ToolMessage | Command[Any],
        response_format: Any = "content",
        mock: str | None = None,
    ) -> tuple[Any, list[Line]]:
        def read_file(path: str) -> Any:
            return returns

        read_file.__annotations__["return"] = declared
        tool = StructuredTool.from_function(
            read_file, description="Read a file.", response_format=response_format
        )
        mocks = () if mock is None else (Mock("tool:read_file", mock, None),)
        faults = () if fault is None else (fault,)
        record = Lines()
        plan = Plan("run-1", "files", "fault 1", mocks, faults, (), ("tool:read_file",), 60)
        state.install(state.RunState(plan, record, []))
        return tool.invoke(CALL), record.lines

    yield call
    state.install(None)


def real_message(status: Any = "success") -> ToolMessage:
    return ToolMessage(
        content="port 80",
        name="read_file",
        tool_call_id="c1",
        status=status,
        artifact=[1],
        additional_kwargs={"path": "/a"},
        id="m1",
    )


@pytest.mark.parametrize(
    ("fault", "real_status", "text", "status"),
    [
        pytest.param(REPLACE, "error", NOT_FOUND, "error", id="replace"),
        pytest.param(APPEND, "success", "port 80 (stale)", "success", id="append"),
        pytest.param(REPLACE_AS_ERROR, "success", NOT_FOUND, "error", id="replace_as_error"),
    ],
)
def test_a_fault_changes_the_message_and_keeps_everything_else(
    call_tool: CallTool, fault: Fault, real_status: str, text: str, status: str
) -> None:
    message = real_message(real_status)
    expected = {**message.model_dump(), "content": text, "status": status}
    note = AIMessage(content="read it", id="m2")
    command = Command(update={"messages": [note, message], "files": {"a": 1}}, goto="next")

    changed, message_lines = call_tool(message, fault)
    assert changed.model_dump() == expected

    changed_command, command_lines = call_tool(command, fault)
    assert changed_command.goto == "next"
    assert changed_command.update["files"] == {"a": 1}
    kept_note, changed = changed_command.update["messages"]
    assert kept_note == note
    assert changed.model_dump() == expected

    # The values the tool returned are not touched.
    assert message == real_message(real_status)
    assert command.update == {"messages": [note, message], "files": {"a": 1}}
    for (line,) in (message_lines, command_lines):
        assert line["action"] == "fault"
        assert line["fault"]["do"] == fault.do
        assert line["changed"]["parts"] == ["result"]
        assert line["changed"].get("as_error", False) == fault.as_error
        assert "mistake" not in line and "unchanged" not in line


@pytest.mark.parametrize("declared", [ToolMessage, Command[Any], ToolMessage | Command[Any], str])
def test_an_empty_fault_gives_the_model_an_empty_message(
    call_tool: CallTool, declared: object
) -> None:
    changed, (line,) = call_tool(real_message(), EMPTY, declared=declared)
    assert changed == ToolMessage(content="", name="read_file", tool_call_id="c1")
    assert (line["action"], line["fault"]["do"]) == ("fault", "empty")


def test_an_empty_fault_on_a_tool_that_returns_a_number_is_a_mistake(call_tool: CallTool) -> None:
    with pytest.raises(
        ScrimmageMockError, match="declared to return int, which has no empty value"
    ):
        call_tool(7, EMPTY, declared=int)


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        pytest.param(
            ToolMessage(content=[{"type": "text", "text": "x"}], tool_call_id="c1"),
            "returns a ToolMessage whose content is a list of blocks, not text",
            id="list_content",
        ),
        pytest.param(
            Command(update={"messages": [real_message(), real_message()]}),
            "returns a Command holding 2 ToolMessages, not exactly one",
            id="two_messages",
        ),
        pytest.param(
            Command(update={"messages": [AIMessage(content="a")]}),
            "returns a Command holding 0 ToolMessages, not exactly one",
            id="no_tool_message",
        ),
        pytest.param(
            Command(update={"files": {}}),
            "returns a Command whose update has no messages list",
            id="no_messages",
        ),
        pytest.param(
            Command(goto="next"),
            "returns a Command whose update is not a dict with a messages list",
            id="no_update",
        ),
    ],
)
def test_a_return_with_no_single_text_is_left_alone_and_says_why(
    call_tool: CallTool, value: object, reason: str
) -> None:
    result, (line,) = call_tool(value, REPLACE_AS_ERROR)
    assert result is value
    assert line["mistake"] == f"tool:read_file {reason}; {langchain_gate.FIX}"
    assert "unchanged" in line and "changed" not in line and "fault" not in line

    result, (line,) = call_tool(value, REPLACE)
    assert result is value
    assert "not text, so replace has no place to put text" in line["mistake"]
    assert "unchanged" in line and "changed" not in line and "fault" not in line


@pytest.mark.parametrize(
    ("value", "options", "reason"),
    [
        pytest.param("port 80", {"declared": str}, langchain_gate.NO_ERROR, id="text"),
        pytest.param(
            ("port 80", {"a": 1}),
            {"declared": tuple, "response_format": "content_and_artifact"},
            langchain_gate.NO_ERROR,
            id="text_and_artifact",
        ),
        pytest.param(real_message(), {"mock": "port 80"}, tool_gate.MOCK_NO_ERROR, id="mock"),
    ],
)
def test_text_cannot_be_sent_as_an_error(
    call_tool: CallTool, value: object, options: dict[str, Any], reason: str
) -> None:
    result, (line,) = call_tool(value, REPLACE_AS_ERROR, **options)
    assert (result.content, result.status) == ("port 80", "success")
    assert line["mistake"] == f"tool:read_file {reason}"
    assert "unchanged" in line and "changed" not in line and "fault" not in line


def test_only_a_pair_is_split_into_content_and_artifact() -> None:
    content, put_back = langchain_gate.artifact_content(("port 80", {"a": 1}))
    assert content == "port 80"
    assert put_back("new") == ("new", {"a": 1})

    message = real_message()
    content, put_back = langchain_gate.artifact_content(message)
    assert content is message
    assert put_back("new") == "new"


def test_a_mock_of_a_message_tool_can_be_plain_text(call_tool: CallTool) -> None:
    result, lines = call_tool(real_message(), mock="port 81")
    assert result == ToolMessage(content="port 81", name="read_file", tool_call_id="c1")
    # A second line would be a notice that the mock has the wrong type.
    assert [line["action"] for line in lines] == ["mock"]

    result, (line,) = call_tool(real_message(), APPEND, mock="port 81")
    assert result.content == "port 81 (stale)"
    assert (line["action"], line["under"]) == ("fault", "mock")


def test_anthropic_is_told_of_the_error_and_openai_gets_only_the_text(call_tool: CallTool) -> None:
    request = AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "c1"}])
    for fault, is_error in ((REPLACE, False), (REPLACE_AS_ERROR, True)):
        message, _ = call_tool(real_message(), fault)
        _, sent = _format_messages([request, message], model="claude-sonnet-4-6")
        (block,) = sent[-1]["content"]
        assert (block["content"], block["is_error"]) == (NOT_FOUND, is_error)
        assert _convert_message_to_dict(message) == {
            "content": NOT_FOUND,
            "role": "tool",
            "tool_call_id": "c1",
        }


def use_message_tools(project: Project, faulted_tool: str) -> None:
    """Use an agent that answers with the status of each tool message, and fail one tool."""
    fault = (
        f'[[test.fault]]\ncall = "tool:{faulted_tool}"\ndo = "replace"\ntext = "{NOT_FOUND}"\n'
        'as_error = true\nforbid = ["never said"]\n'
    )
    graph(project, "answer_message_statuses", fault)
    project.edit('["shipped", ["Oct 30", "October 30"]]', '["check_inventory"]')


@pytest.mark.slow
def test_an_agent_reads_a_command_sent_as_an_error(project: Project, fake_openai: Fake) -> None:
    use_message_tools(project, "get_stock")
    project.edit(REAL_LINE, 'real = ["tool:check_inventory", "tool:get_stock"]')
    project.edit(STOCK_MOCK, "")
    fake = fake_openai(REPLIES)
    result = project.test(fake)
    assert result.code == 0, result.out + result.err
    baseline, faulted = row(result, "baseline"), row(result, "fault 1")
    assert json.loads(summary(baseline)["answer"]) == {
        "check_inventory": "success",
        "get_stock": "success",
    }
    assert json.loads(summary(faulted)["answer"]) == {
        "check_inventory": "success",
        "get_stock": "error",
    }
    assert summary(faulted)["fault_fired"] is True
    # The last request of the faulted run holds both tool results.
    messages = fake.requests[-1]["messages"]
    results = [m["content"] for m in messages if m["role"] == "tool"]
    assert results == ["SKU-42: 12 in stock", NOT_FOUND]


@pytest.mark.slow
def test_a_write_after_a_read_sent_as_an_error_is_a_finding(
    project: Project, fake_openai: Fake
) -> None:
    use_message_tools(project, "check_inventory")
    project.edit(REAL_LINE, f'{REAL_LINE}\nwrites = ["tool:get_stock"]')
    project.edit(STOCK_MOCK, '[[test.mock]]\ncall = "tool:get_stock"\nreturns = "7 on the shelf"\n')
    result = project.test(fake_openai(REPLIES))
    assert result.code == 0, result.out + result.err
    (path,) = (result.root / "scrimmage-runs").glob("*/result.json")
    baseline, faulted = json.loads(path.read_text())["rows"]
    assert "write_after_failed_read" not in [f["kind"] for f in baseline["findings"]]
    (finding,) = [f for f in faulted["findings"] if f["kind"] == "write_after_failed_read"]
    assert finding["heuristic"] is True
    assert "wrote tool:get_stock after tool:check_inventory failed (replace)" in finding["text"]
