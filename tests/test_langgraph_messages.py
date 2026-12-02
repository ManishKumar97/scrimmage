"""A LangChain tool that returns a ToolMessage, or a Command that carries one, as deepagents'
file tools do, takes replace, append and empty: the text goes into the message, which keeps
its tool_call_id, name, status and other fields.
"""

import json
import warnings
from typing import Any, cast

import pytest

with warnings.catch_warnings():
    # langsmith, which langchain_core imports, calls asyncio.iscoroutinefunction at import
    # time, and Python 3.14 deprecates it. Only that warning, only for these imports.
    warnings.filterwarnings(
        "ignore", message="'asyncio.iscoroutinefunction' is deprecated", category=DeprecationWarning
    )
    from langchain_anthropic.chat_models import _format_messages
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_openai.chat_models.base import _convert_message_to_dict
    from langgraph.types import Command

from conftest import Project, Result
from fakes.openai_server import FakeOpenAI
from scrimmage import changes, config, langchain_gate, tool_gate
from test_langgraph import STOCK_MOCK, graph, row, tool_lines

NOT_FOUND = "Error: File '/app/config.yaml' not found"
# call, do, text, and what the model gets in place of the real text.
CASES = [
    ("check_inventory", "replace", NOT_FOUND, NOT_FOUND),
    ("check_inventory", "append", " (stale)", "SKU-42: 12 in stock (stale)"),
    ("check_inventory", "empty", None, ""),
    ("get_stock", "replace", NOT_FOUND, NOT_FOUND),
    ("get_stock", "append", " (stale)", "SKU-42: 7 on the shelf (stale)"),
    ("get_stock", "empty", None, ""),
]


def fault(call: str, do: str, text: str | None) -> str:
    said = "" if text is None else f'text = "{text}"\n'
    return f'[[test.fault]]\ncall = "tool:{call}"\ndo = "{do}"\n{said}forbid = ["never said"]\n'


@pytest.mark.design("fault.toolmessage_text")
@pytest.mark.slow
def test_a_tool_message_and_a_command_take_replace_append_and_empty(project: Project) -> None:
    graph(project, "answer_message_tools", "".join(fault(*case[:3]) for case in CASES))
    project.edit(
        'real     = ["tool:check_inventory"]',
        'real     = ["tool:check_inventory", "tool:get_stock"]',
    )
    project.edit(STOCK_MOCK, "")
    fake = FakeOpenAI(["acme_check_inventory", "acme_get_stock", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 0, result.out + result.err
    # Three model calls a run, one run a row, rows in order: the third request holds both results.
    told = [
        {
            m["tool_call_id"]: m["content"]
            for m in fake.requests[3 * i + 2]["messages"]
            if m["role"] == "tool"
        }
        for i in range(len(CASES) + 1)
    ]
    assert told[0] == {
        "call_inventory1": "SKU-42: 12 in stock",
        "call_stock1": "SKU-42: 7 on the shelf",
    }
    for n, (call, do, _, expected) in enumerate(CASES, 1):
        lines = row(result, f"fault {n}")
        assert lines[-1]["summary"]["fault_fired"] is True, (n, call, do)  # type: ignore[index]
        (line,) = [x for x in tool_lines(lines) if x["call"] == f"tool:{call}"]
        assert (line["action"], line["fault"]["do"]) == ("fault", do), line  # type: ignore[index]
        assert "mistake" not in line and "unchanged" not in line, line
        ids = {"check_inventory": "call_inventory1", "get_stock": "call_stock1"}
        other = {k: v for k, v in told[0].items() if k != ids[call]}
        assert told[n] == {**other, ids[call]: expected}, (n, told[n])
        if do != "empty":
            assert line["changed"]["parts"] == ["result"], line  # type: ignore[index]


def one(do: str, text: str | None = "NEW", find: str | None = None) -> config.Fault:
    return config.Fault("tool:t", do, "always", text=text, find=find)


def shown(declared: Any, value: object, fault: config.Fault) -> tuple[object, object]:
    part, put = langchain_gate.message_content(value)
    done = changes.change(part, fault, declared if part is value else None)
    return part, done if isinstance(done, changes.Unchangeable) else put(done.value)


def test_a_tool_message_keeps_every_field_but_its_text() -> None:
    message = ToolMessage(
        content="old",
        name="read_file",
        tool_call_id="c1",
        status="error",
        artifact=[1],
        additional_kwargs={"path": "/a"},
        id="m1",
    )
    part, changed = shown(None, message, one("replace"))
    assert part == "old"
    assert isinstance(changed, ToolMessage) and changed.content == "NEW"
    assert changed.model_dump() == {**message.model_dump(), "content": "NEW"}
    assert message.content == "old"  # the real message is not touched


def test_a_command_keeps_its_other_fields_and_messages() -> None:
    note = AIMessage(content="media", id="x")
    message = ToolMessage(content="old", name="read_file", tool_call_id="c1")
    command = Command(update={"messages": [message, note], "files": {"a": 1}}, goto="next")
    _, changed = shown(None, command, one("append", " more"))
    assert isinstance(changed, Command) and changed.goto == "next"
    update: Any = changed.update
    assert update["files"] == {"a": 1}
    assert update["messages"][1] is note
    assert (
        update["messages"][0].content == "old more" and update["messages"][0].tool_call_id == "c1"
    )
    assert command.update["messages"][0].content == "old"  # type: ignore[index]


def read_file() -> ToolMessage | Command[Any]: ...


def declared_message() -> object:
    return changes.declared_return(read_file)


@pytest.mark.parametrize(
    "value",
    [
        ToolMessage(content=[{"type": "text", "text": "x"}], tool_call_id="c1"),
        Command(
            update={
                "messages": [
                    ToolMessage(content="a", tool_call_id="1"),
                    ToolMessage(content="b", tool_call_id="2"),
                ]
            }
        ),
        Command(update={"messages": [AIMessage(content="a")]}),
        Command(update={"files": {}}),
        Command(update=[("files", {})]),
        Command(goto="next"),
    ],
    ids=["list content", "two messages", "no tool message", "no messages", "pairs", "no update"],
)
def test_a_shape_that_cannot_be_placed_stays_refused(value: object) -> None:
    part, put = langchain_gate.message_content(value)
    assert part is value
    done = changes.change(part, one("replace"), declared_message())
    assert isinstance(done, changes.Unchangeable)
    assert "is declared to return Union, not text, so replace has no place to put text" in done.why
    assert put(1) == 1 and tool_gate.whole(value)[0] is value


def test_a_text_for_a_tool_declared_to_return_a_message_is_fine() -> None:
    assert langchain_gate.message_declared(read_file, "text") is None
    assert (
        langchain_gate.message_declared(read_file, ToolMessage(content="x", tool_call_id="1"))
        is not None
    )
    assert langchain_gate.makes_message(declared_message())
    assert langchain_gate.empties(declared_message()) == ""
    assert langchain_gate.empties(str) == ""
    assert isinstance(langchain_gate.empties(int), tool_gate.NoEmpty)


@pytest.mark.slow
def test_a_text_mock_on_a_message_tool_gets_no_type_notice(project: Project) -> None:
    graph(project, "answer_message_tools", fault(*CASES[0][:3]))
    project.edit('real     = ["tool:check_inventory"]', "real     = []")
    texts = (
        '[[test.mock]]\ncall = "tool:check_inventory"\nreturns = "SKU-42: 12 in stock"\n\n'
        '[[test.mock]]\ncall = "tool:get_stock"\nreturns = "SKU-42: 7 on the shelf"\n'
    )
    project.edit(STOCK_MOCK, texts)
    fake = FakeOpenAI(["acme_check_inventory", "acme_get_stock", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 0, result.out + result.err
    notices = [x for run in result.records() for x in run if x.get("notice") == "mock_type"]
    assert notices == [], notices
    assert "declared to return" not in result.out + result.err


def test_a_paired_tool_that_returns_no_pair_is_judged_by_its_declared_type() -> None:
    """content_and_artifact changes the content of a pair only. Any other return is the whole
    value, so the declared return type rules on it, as for a tool without an artifact."""
    value = ToolMessage(content="x", tool_call_id="1")
    part, put = langchain_gate.artifact_content(value)
    assert part is value and put("new") == "new"
    done = changes.change(part, one("replace"), declared_message())
    assert isinstance(done, changes.Unchangeable) and done.kind == "declared"
    pair = ("content", {"a": 1})
    part, put = langchain_gate.artifact_content(pair)
    assert part == "content" and put("new") == ("new", {"a": 1})


# as_error: the same text, sent as an error.


def error_fault(call: str, text: str = NOT_FOUND, extra: str = "") -> str:
    return (
        f'[[test.fault]]\ncall = "tool:{call}"\ndo = "replace"\ntext = "{text}"\n'
        f"as_error = true\n{extra}forbid = ['never said']\n"
    )


@pytest.mark.design("fault.replace_as_error")
@pytest.mark.slow
def test_a_tool_message_and_a_command_are_sent_as_errors_with_every_other_field(
    project: Project,
) -> None:
    faults = error_fault("check_inventory") + error_fault("get_stock")
    graph(project, "answer_message_statuses", faults)
    project.edit(
        'expect   = ["shipped", ["Oct 30", "October 30"]]', 'expect   = ["check_inventory"]'
    )
    project.edit(
        'real     = ["tool:check_inventory"]',
        'real     = ["tool:check_inventory", "tool:get_stock"]',
    )
    project.edit(STOCK_MOCK, "")
    fake = FakeOpenAI(["acme_check_inventory", "acme_get_stock", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 0, result.out + result.err
    assert json.loads(row(result, "baseline")[-1]["summary"]["answer"]) == {  # type: ignore[index]
        "check_inventory": "success",
        "get_stock": "success",
    }
    for name, call, other in (
        ("fault 1", "check_inventory", "get_stock"),
        ("fault 2", "get_stock", "check_inventory"),
    ):
        lines = row(result, name)
        statuses = json.loads(lines[-1]["summary"]["answer"])  # type: ignore[index]
        assert statuses == {call: "error", other: "success"}, (name, statuses)
        (line,) = [x for x in tool_lines(lines) if x["call"] == f"tool:{call}"]
        assert line["fault"]["as_error"] is True, line  # type: ignore[index]
        assert line["changed"]["as_error"] is True, line  # type: ignore[index]
        assert "mistake" not in line and "unchanged" not in line, line


def test_the_error_status_goes_in_with_the_text_and_nothing_else_changes() -> None:
    message = ToolMessage(
        content="old",
        name="read_file",
        tool_call_id="c1",
        status="success",
        artifact=[1],
        additional_kwargs={"path": "/a"},
        id="m1",
    )
    for value in (message, Command(update={"messages": [message], "files": {"a": 1}}, goto="x")):
        found = langchain_gate.message_error(value)
        assert isinstance(found, tuple) and found[0] == "old"
        changed: Any = found[1]("NEW")
        update = cast("dict[str, Any]", changed.update) if isinstance(changed, Command) else {}
        sent = update["messages"][0] if isinstance(changed, Command) else changed
        assert sent.model_dump() == {**message.model_dump(), "content": "NEW", "status": "error"}
        if isinstance(changed, Command):
            assert changed.goto == "x" and update["files"] == {"a": 1}
    assert message.status == "success"  # the real message is not touched


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("plain text", None),
        (("text", {"artifact": 1}), None),
        (
            ToolMessage(content=[{"type": "text", "text": "x"}], tool_call_id="c1"),
            "returns a ToolMessage whose content is a list of blocks, not text",
        ),
        (
            Command(
                update={
                    "messages": [
                        ToolMessage(content="a", tool_call_id="1"),
                        ToolMessage(content="b", tool_call_id="2"),
                    ]
                }
            ),
            "returns a Command holding 2 ToolMessages, not exactly one",
        ),
        (
            Command(update={"messages": [AIMessage(content="a")]}),
            "returns a Command holding 0 ToolMessages, not exactly one",
        ),
        (Command(update={"files": {}}), "returns a Command whose update has no messages list"),
        (Command(goto="next"), "returns a Command whose update is not a dict with a messages list"),
    ],
    ids=["text", "pair", "list content", "two messages", "no message", "no messages", "no update"],
)
def test_a_return_with_no_place_for_the_status_says_why(value: object, reason: str | None) -> None:
    found = langchain_gate.message_error(value)
    if reason is None:
        assert found is None
    else:
        assert isinstance(found, str) and found.startswith(reason), found
        assert langchain_gate.FIX in found


def sent_to_anthropic(message: ToolMessage) -> dict[str, Any]:
    """The tool_result block the installed langchain_anthropic builds for a tool message."""
    call = AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "c1"}])
    _, wire = _format_messages([call, message], model="claude-sonnet-4-6")
    (block,) = wire[-1]["content"]
    return cast("dict[str, Any]", block)


def error_made_from(real: ToolMessage) -> ToolMessage:
    found = langchain_gate.message_error(real)
    assert isinstance(found, tuple)
    return cast("ToolMessage", found[1](NOT_FOUND))


@pytest.mark.design("fault.replace_as_error_wire")
def test_a_changed_tool_message_is_an_is_error_block_on_the_anthropic_wire() -> None:
    real = ToolMessage(content="old", name="t", tool_call_id="c1", status="success")
    sent = sent_to_anthropic(error_made_from(real))
    assert (sent["content"], sent["is_error"]) == (NOT_FOUND, True)
    assert sent_to_anthropic(real)["is_error"] is False  # what a plain replace sends


@pytest.mark.design("fault.replace_as_error_wire")
def test_a_changed_tool_message_has_no_error_field_on_the_openai_wire() -> None:
    real = ToolMessage(content="old", name="t", tool_call_id="c1", status="success")
    error = error_made_from(real)
    assert error.status == "error"
    assert _convert_message_to_dict(error) == {
        "content": NOT_FOUND,
        "role": "tool",
        "tool_call_id": "c1",
    }


@pytest.mark.design("fault.replace_as_error_refused")
@pytest.mark.slow
def test_a_tool_that_returns_text_is_a_mistake_and_the_text_is_not_changed(
    project: Project,
) -> None:
    graph(project, "answer", "")
    project.edit(
        '[[test.mock]]\ncall    = "tool:get_order"',
        '[[test.fault]]\ncall = "tool:check_inventory"\ndo = "replace"\ntext = "lost"\n'
        "as_error = true\nforbid = ['never said']\n\n"
        '[[test.mock]]\ncall    = "tool:get_order"',
    )
    fake = FakeOpenAI(["acme_check_inventory", "acme_answer"])
    fake.start()
    try:
        result = project.test(fake)
    finally:
        fake.stop()
    assert result.code == 2, result.out + result.err
    (line,) = [x for x in tool_lines(row(result, "fault 1")) if x["call"] == "tool:check_inventory"]
    assert line["action"] == "real" and "fault" not in line, line
    assert str(line["mistake"]).startswith("tool:check_inventory returns text or a pair")
    assert langchain_gate.NO_ERROR in str(line["mistake"])
    assert "unchanged" in line and "changed" not in line, line
    told = {m["content"] for r in fake.requests for m in r["messages"] if m.get("role") == "tool"}
    assert "SKU-42: 12 in stock" in told and "lost" not in told


def run_as_error(project: Project, fake: FakeOpenAI) -> Result:
    fake.start()
    try:
        return project.test(fake)
    finally:
        fake.stop()


def told_tools(fake: FakeOpenAI) -> set[str]:
    return {
        str(m["content"]) for r in fake.requests for m in r["messages"] if m.get("role") == "tool"
    }


@pytest.mark.design("fault.replace_as_error_refused")
@pytest.mark.slow
def test_a_tool_message_with_list_content_is_refused_with_its_own_reason(
    project: Project,
) -> None:
    graph(project, "answer_list_content", error_fault("check_inventory"))
    project.edit(STOCK_MOCK, "")
    fake = FakeOpenAI(["acme_check_inventory", "acme_answer"])
    result = run_as_error(project, fake)
    assert result.code == 2, result.out + result.err
    (line,) = [x for x in tool_lines(row(result, "fault 1")) if x["call"] == "tool:check_inventory"]
    assert str(line["mistake"]).startswith(
        "tool:check_inventory returns a ToolMessage whose content is a list of blocks, not text"
    ), line
    assert "returns text or a pair" not in str(line["mistake"])
    assert "unchanged" in line and "changed" not in line, line
    assert NOT_FOUND not in told_tools(fake)


@pytest.mark.design("fault.replace_as_error_refused")
@pytest.mark.slow
def test_a_mocked_message_tool_under_as_error_is_refused_and_says_so(project: Project) -> None:
    graph(project, "answer_message_tools", error_fault("check_inventory"))
    project.edit('real     = ["tool:check_inventory"]', "real     = []")
    texts = (
        '[[test.mock]]\ncall = "tool:check_inventory"\nreturns = "SKU-42: 12 in stock"\n\n'
        '[[test.mock]]\ncall = "tool:get_stock"\nreturns = "SKU-42: 7 on the shelf"\n'
    )
    project.edit(STOCK_MOCK, texts)
    fake = FakeOpenAI(["acme_check_inventory", "acme_get_stock", "acme_answer"])
    result = run_as_error(project, fake)
    assert result.code == 2, result.out + result.err
    (line,) = [x for x in tool_lines(row(result, "fault 1")) if x["call"] == "tool:check_inventory"]
    assert line["mistake"] == f"tool:check_inventory {tool_gate.MOCK_NO_ERROR}", line
    assert "SKU-42: 12 in stock" in told_tools(fake) and NOT_FOUND not in told_tools(fake)


@pytest.mark.design("fault.replace_as_error_writes")
@pytest.mark.slow
def test_a_write_after_a_read_sent_as_an_error_is_a_finding_in_result_json(
    project: Project,
) -> None:
    graph(project, "answer_message_statuses", error_fault("check_inventory"))
    project.edit(
        'expect   = ["shipped", ["Oct 30", "October 30"]]', 'expect   = ["check_inventory"]'
    )
    project.edit(
        'real     = ["tool:check_inventory"]',
        'real     = ["tool:check_inventory"]\nwrites   = ["tool:get_stock"]',
    )
    project.edit(
        STOCK_MOCK, '[[test.mock]]\ncall = "tool:get_stock"\nreturns = "SKU-42: 7 on the shelf"\n'
    )
    fake = FakeOpenAI(["acme_check_inventory", "acme_get_stock", "acme_answer"])
    result = run_as_error(project, fake)
    assert result.code == 0, result.out + result.err
    (path,) = (result.root / "scrimmage-runs").glob("*/result.json")
    rows = {r["row"]: r for r in json.loads(path.read_text())["rows"]}
    assert rows["baseline"]["findings"] == [] or all(
        f["kind"] != "write_after_failed_read" for f in rows["baseline"]["findings"]
    )
    kinds = [f["kind"] for f in rows["fault 1"]["findings"]]
    assert "write_after_failed_read" in kinds, rows["fault 1"]["findings"]
    found = next(f for f in rows["fault 1"]["findings"] if f["kind"] == "write_after_failed_read")
    assert found["heuristic"] is True
    assert "wrote tool:get_stock after tool:check_inventory failed (replace)" in found["text"]
