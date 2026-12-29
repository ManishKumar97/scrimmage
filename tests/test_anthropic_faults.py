"""Tests of the faults that change or build an Anthropic reply.

They use the real anthropic library and Scrimmage's gate. A local stand-in answers as Anthropic.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from model_gate import GUARD, Gate, Provider, anthropic_client, guard
from scrimmage import changes, runner, state
from scrimmage.config import Fault
from scrimmage.errors import ScrimmageMockError
from scrimmage.prices import Rates

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
MODEL = "claude-test"
QUESTION: Any = {"role": "user", "content": "hi"}

REAL_ANSWER = (FIXTURES / "real_answer.json").read_bytes()
REAL_ANSWER_TEXT = json.loads(REAL_ANSWER)["content"][0]["text"]
REAL_DECLINE = json.loads((FIXTURES / "real_decline_address.json").read_bytes())
REAL_TOOL_CALL = (FIXTURES / "real_tool_use.json").read_bytes()
REAL_CUT_TOOL_CALL = json.loads((FIXTURES / "real_tool_use_cut.json").read_bytes())

THINKING = json.loads((FIXTURES / "real_decline.json").read_bytes())["content"][0]
REDACTED_THINKING = {"type": "redacted_thinking", "data": "[scrubbed]"}
FIRST_TEXT = "The order shipped on Tuesday, and it will arrive on Friday."
SECOND_TEXT = "Tell me if you want the tracking number as well."
TOOL_CALL = json.loads(REAL_TOOL_CALL)["content"][0]

GET_ORDER = {"name": "get_order", "input_schema": {"type": "object", "properties": {}}}
GET_STOCK = {"name": "get_stock", "input_schema": {"type": "object", "properties": {}}}
NAMED_TOOL = {"type": "tool", "name": "get_order"}
JSON_ANSWER = {"format": {"type": "json_schema", "schema": {"type": "object"}}}
CACHED = {"cache_control": {"type": "ephemeral"}}


@pytest.fixture(autouse=True)
def gated() -> Iterator[None]:
    yield
    state.install(None)


def to_json(value: object) -> bytes:
    """Write JSON as Anthropic does, with no spaces and with every letter as it is."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def real_reply(*blocks: dict[str, Any], stop_reason: str = "tool_use") -> bytes:
    """Put these content blocks in a real reply."""
    reply = json.loads(REAL_ANSWER)
    return to_json({**reply, "content": blocks, "stop_reason": stop_reason})


def start_run(
    word: str,
    *replies: bytes,
    when: str = "always",
    content_type: str = "application/json",
    **settings: Any,
) -> tuple[Gate, Provider, anthropic.Anthropic]:
    """Start a run with this fault. The provider sends these replies, then only a 400."""
    fault = Fault("model", word, when, **settings)
    gate = Gate(fault, hosts=(), prices=((MODEL, Rates(3.0, 15.0)),))
    gate.run.listed.update(("get_order", "get_stock"))
    remaining = list(replies)

    def answer(request: httpx2.Request) -> httpx2.Response:
        if remaining:
            headers = {"content-type": content_type}
            return httpx2.Response(200, content=remaining.pop(0), headers=headers)
        error = {"type": "invalid_request_error", "message": "messages: bad"}
        return httpx2.Response(400, json={"type": "error", "error": error})

    provider = Provider(gate.events, answer)
    return gate, provider, anthropic_client(provider)


def ask(client: anthropic.Anthropic, **request: Any) -> tuple[anthropic.types.Message, bytes]:
    """Return the reply as the library reads it, and its bytes."""
    request = {"messages": [QUESTION], **request}
    reply = client.messages.with_raw_response.create(model=MODEL, max_tokens=64, **request)
    return reply.parse(), reply.http_response.content


# Faults that change a real reply


@pytest.mark.parametrize(
    ("word", "settings", "new_first", "new_second", "parts"),
    [
        ("replace", {"text": "NEW"}, "NEW", "NEW", ["content[2].text", "content[3].text"]),
        (
            "replace",
            {"text": "Monday", "find": "Tuesday"},
            "The order shipped on Monday, and it will arrive on Friday.",
            SECOND_TEXT,
            ["content[2].text"],
        ),
        (
            "garble",
            {},
            changes.garbled(FIRST_TEXT)[0],
            changes.garbled(SECOND_TEXT)[0],
            ["content[2].text", "content[3].text"],
        ),
    ],
    ids=["replace", "replace with find", "garble"],
)
def test_replace_and_garble_change_the_text_and_no_other_byte(
    word: str, settings: dict[str, str], new_first: str, new_second: str, parts: list[str]
) -> None:
    def reply_with(first: str, second: str) -> bytes:
        texts = text_block(first), text_block(second)
        return real_reply(THINKING, REDACTED_THINKING, *texts, TOOL_CALL)

    gate, provider, client = start_run(word, reply_with(FIRST_TEXT, SECOND_TEXT), **settings)
    _, body = ask(client)
    assert body == reply_with(new_first, new_second)
    assert len(provider.sent) == 1
    assert gate.line["status"] == 200 and "unchanged" not in gate.line
    assert gate.line["changed"]["parts"] == parts


def test_truncate_cuts_the_first_text_and_drops_what_follows() -> None:
    start = THINKING, REDACTED_THINKING
    real = real_reply(*start, text_block(FIRST_TEXT), text_block(SECOND_TEXT), TOOL_CALL)
    gate, _, client = start_run("truncate", real)
    _, body = ask(client)
    cut_text = text_block("The order shipped on Tuesday,")
    assert body == real_reply(*start, cut_text, stop_reason="max_tokens")
    assert gate.line["changed"]["parts"] == ["content[2].text"]


def test_truncate_with_no_text_cuts_the_first_tool_call_as_a_real_cut_does() -> None:
    second_call = {**TOOL_CALL, "id": "toolu_second"}
    _, _, client = start_run("truncate", real_reply(THINKING, TOOL_CALL, second_call))
    message, body = ask(client)
    cut_call = {**REAL_CUT_TOOL_CALL["content"][0], "id": TOOL_CALL["id"]}
    assert body == real_reply(THINKING, cut_call, stop_reason="max_tokens")
    assert message.stop_reason == REAL_CUT_TOOL_CALL["stop_reason"]


@pytest.mark.parametrize(
    ("word", "real", "why"),
    [
        ("replace", REAL_TOOL_CALL, "the reply has only tool calls and no text"),
        ("garble", real_reply(THINKING), "the reply has no text"),
        ("truncate", real_reply(THINKING), "the reply has no text and no tool call"),
    ],
)
def test_a_reply_with_nothing_to_change_is_left_as_it_is_and_the_record_says_why(
    word: str, real: bytes, why: str
) -> None:
    settings = {"text": "NEW"} if word == "replace" else {}
    gate, _, client = start_run(word, real, **settings)
    _, body = ask(client)
    assert body == real
    assert gate.line["unchanged"] == {"do": word, "why": why}
    assert "mistake" not in gate.line


def test_replace_leaves_a_streamed_reply_as_it_is_and_records_a_mistake() -> None:
    real = (FIXTURES / "real_stream_answer.sse").read_bytes()
    gate, _, client = start_run("replace", real, content_type="text/event-stream", text="NEW")
    with client.messages.stream(model=MODEL, max_tokens=64, messages=[QUESTION]) as stream:
        text = "".join(stream.text_stream)
    assert text and "NEW" not in text
    assert (gate.line["action"], gate.line["status"]) == ("real", 200)
    assert "needs a reply that is not streamed" in gate.line["mistake"]


def test_anthropic_accepted_a_changed_text_beside_its_unchanged_thinking_block() -> None:
    """The saved request and its real reply are why Scrimmage never changes a thinking block."""
    first_reply = json.loads((FIXTURES / "real_thinking_reply.json").read_bytes())
    request = json.loads((FIXTURES / "real_thinking_resent_request.json").read_bytes())
    second_reply = json.loads((FIXTURES / "real_thinking_resent_reply.json").read_bytes())
    thinking, _ = first_reply["content"]
    _, assistant, _ = request["messages"]
    sent_thinking, sent_text = assistant["content"]
    assert thinking["type"] == "thinking" and sent_thinking == thinking
    assert changes.GARBLE_TOKEN in sent_text["text"]
    assert second_reply["type"] == "message" and second_reply["stop_reason"] == "end_turn"


# Faults that build a whole reply


@pytest.mark.parametrize(
    ("word", "settings"),
    [("refuse", {}), ("refuse", {"form": "classifier"}), ("unknown tool", {})],
    ids=["refuse", "refuse as the classifier", "unknown tool"],
)
def test_a_built_reply_sends_nothing_and_costs_nothing(word: str, settings: dict[str, str]) -> None:
    gate, provider, client = start_run(word, **settings)
    message, _ = ask(client, tools=[GET_ORDER])
    assert provider.sent == []
    assert gate.budget.reserved == [] and gate.sink.settles == []
    assert (gate.line["action"], gate.line["status"]) == ("fault", 200)
    assert "cost_usd" not in gate.line
    assert message.usage.input_tokens > 0


@pytest.mark.parametrize("form", [None, "plain"])
def test_refuse_is_laid_out_as_a_real_decline(form: str | None) -> None:
    gate, _, client = start_run("refuse", form=form)
    # Neither setting stops a model from answering in words.
    message, body = ask(client, tool_choice={"type": "auto"}, output_config={"effort": "high"})
    text = "I can't provide that."
    assert REAL_DECLINE["content"][0]["text"].startswith(text)
    tokens = {"input_tokens": message.usage.input_tokens, "output_tokens": 10}
    assert body == to_json(
        {
            **REAL_DECLINE,
            "model": MODEL,
            "id": message.id,
            "content": [text_block(text)],
            "usage": {**REAL_DECLINE["usage"], **tokens},
        }
    )
    assert re.fullmatch(r"msg_[A-Za-z0-9]{24}", message.id)
    assert gate.line["fault"].get("form") == form


def test_refuse_as_the_classifier_has_no_content_and_fits_any_request() -> None:
    gate, _, client = start_run("refuse", form="classifier")
    message, body = ask(client, tool_choice={"type": "any"}, output_config=JSON_ANSWER)
    reply = json.loads(body)
    documented = json.loads((FIXTURES / "doc_refusal.json").read_bytes())
    assert message.stop_reason == documented["stop_reason"] == "refusal"
    assert reply["content"] == documented["content"] == []
    assert reply["stop_details"] == {"type": "refusal", "category": None, "explanation": None}
    assert list(reply["stop_details"]) == list(documented["stop_details"])
    assert message.usage.output_tokens == 0
    assert gate.line["fault"]["form"] == "classifier"


def test_the_json_report_names_the_refusal_form() -> None:
    shown = runner.fault_json(Fault("model", "refuse", "always", form="classifier"))
    assert shown is not None and shown["form"] == "classifier"


def test_unknown_tool_is_laid_out_as_a_real_tool_call() -> None:
    _, _, client = start_run("unknown tool")
    message, body = ask(client, tools=[GET_ORDER])
    [block] = message.content
    assert block.type == "tool_use"
    real = json.loads(REAL_TOOL_CALL)
    tokens = {"input_tokens": message.usage.input_tokens, "output_tokens": 10}
    assert body == to_json(
        {
            **real,
            "model": MODEL,
            "id": message.id,
            "content": [{**TOOL_CALL, "id": block.id, "name": "get_order_v2", "input": {}}],
            "usage": {**real["usage"], **tokens},
        }
    )
    assert re.fullmatch(r"msg_[A-Za-z0-9]{24}", message.id)
    assert re.fullmatch(r"toolu_01[A-Za-z0-9]{22}", block.id)


def test_unknown_tool_calls_a_tool_that_only_the_same_conversation_offered_before() -> None:
    _, _, client = start_run("unknown tool")

    def called_tool(system: object, content: object, *tools: dict[str, Any]) -> str:
        messages = [{"role": "user", "content": content}]
        message, _ = ask(client, system=system, messages=messages, tools=tools)
        [block] = message.content
        assert block.type == "tool_use"
        return block.name

    assert called_tool("You refund.", "hi", GET_ORDER, GET_STOCK) == "get_order_v2"
    assert called_tool("You triage.", "hi", GET_STOCK) == "get_stock_v2"
    assert called_tool("You refund.", "hi", GET_STOCK) == "get_order"
    # The same conversation, with its texts written as blocks and marked for the cache.
    system = [{**text_block("You refund."), **CACHED}]
    assert called_tool(system, [text_block("hi")], GET_STOCK) == "get_order"
    assert called_tool(system, [{**text_block("hi"), **CACHED}], GET_STOCK) == "get_order"


@pytest.mark.parametrize(
    ("request_fields", "why"),
    [
        ({}, "the request offers no tools the agent runs"),
        ({"tools": [GET_ORDER], "tool_choice": {"type": "none"}}, 'tool_choice "none"'),
        ({"tools": [GET_ORDER], "tool_choice": NAMED_TOOL}, "names the tool to call"),
    ],
    ids=["no tools", "none", "named"],
)
def test_unknown_tool_leaves_the_real_reply_where_a_model_could_not_pick_a_tool(
    request_fields: dict[str, Any], why: str
) -> None:
    gate, provider, client = start_run("unknown tool", REAL_ANSWER)
    _, body = ask(client, **request_fields)
    assert body == REAL_ANSWER and len(provider.sent) == 1
    assert gate.line["action"] == "real" and why in gate.line["unchanged"]["why"]


# Faults that do not fit the request


@pytest.mark.parametrize(
    ("word", "settings", "request_fields", "problem"),
    [
        ("refuse", {}, {"tool_choice": {"type": "any"}}, 'sets tool_choice "any"'),
        ("refuse", {"form": "plain"}, {"tool_choice": NAMED_TOOL}, 'sets tool_choice "tool"'),
        ("refuse", {}, {"output_config": JSON_ANSWER}, "sets output_config.format"),
        (
            "unknown tool",
            {"tool": "get_stock"},
            {"tools": [GET_ORDER, GET_STOCK]},
            "names 'get_stock', which this request offers",
        ),
        ("unknown tool", {}, {"tools": [GET_ORDER], "stream": True}, "is a streamed request"),
    ],
    ids=["any tool", "named tool", "JSON answer", "offered tool", "streamed"],
)
def test_a_fault_that_does_not_fit_the_request_is_a_mistake_and_nothing_is_sent(
    word: str, settings: dict[str, str], request_fields: dict[str, Any], problem: str
) -> None:
    gate, provider, client = start_run(word, **settings)
    with pytest.raises(anthropic.APIConnectionError) as caught:
        ask(client, **request_fields)
    message = str(caught.value.__cause__)
    assert problem in message
    assert ('write form = "classifier" on this row' in message) == (word == "refuse")
    assert provider.sent == []
    assert gate.line["reason"] == "mistake"


def test_a_refusal_form_on_an_openai_call_is_a_mistake_and_nothing_is_sent() -> None:
    gate = Gate(Fault("model", "refuse", "always", model=GUARD, form="classifier"))
    provider = Provider(gate.events)
    with pytest.raises(ScrimmageMockError, match="is an OpenAI call, and refuse has one form"):
        guard(provider).chat.completions.create(
            model=GUARD, messages=[{"role": "user", "content": "hi"}]
        )
    assert provider.sent == []
    assert gate.line["reason"] == "mistake"


# A 400 that the fault may have caused


def answer_to(tool_call_id: str) -> list[dict[str, Any]]:
    result = {"type": "tool_result", "tool_use_id": tool_call_id, "content": "ok"}
    return [{"role": "user", "content": [result]}]


def go_on_after(content: object) -> list[dict[str, Any]]:
    return [QUESTION, {"role": "assistant", "content": content}, {"role": "user", "content": "go"}]


GARBLED_TEXT = changes.garbled(REAL_ANSWER_TEXT)[0]


@pytest.mark.parametrize(
    ("word", "real", "next_messages", "marked"),
    [
        ("truncate", REAL_TOOL_CALL, answer_to(TOOL_CALL["id"]), True),
        ("truncate", REAL_TOOL_CALL, answer_to("toolu_other"), False),
        ("truncate", REAL_TOOL_CALL, go_on_after([TOOL_CALL]), True),
        ("garble", REAL_ANSWER, go_on_after(GARBLED_TEXT), True),
        (
            "garble",
            REAL_ANSWER,
            go_on_after([{**text_block(GARBLED_TEXT), "citations": None}]),
            True,
        ),
        ("garble", REAL_ANSWER, go_on_after(REAL_ANSWER_TEXT), False),
    ],
    ids=[
        "answers the tool call",
        "answers another tool call",
        "repeats the tool call",
        "repeats the changed text",
        "repeats the changed text as a block",
        "holds the text before the change",
    ],
)
def test_a_400_is_marked_only_when_the_request_repeats_or_answers_the_faulted_reply(
    word: str, real: bytes, next_messages: list[dict[str, Any]], marked: bool
) -> None:
    gate, _, client = start_run(word, real, when="first 1")
    ask(client)
    with pytest.raises(anthropic.BadRequestError):
        ask(client, messages=next_messages)
    first, second = [line for line in gate.sink.lines if line.get("kind") == "model"]
    assert (first["action"], first["status"]) == ("fault", 200)
    assert "after_reply_fault" not in first
    assert (second["action"], second["status"]) == ("real", 400)
    assert second.get("after_reply_fault", False) is marked
