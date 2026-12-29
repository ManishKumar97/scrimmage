"""The change a fault makes to a tool's result, a web reply or a model's reply."""

import copy
import gzip
import json
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest

from scrimmage import changes
from scrimmage.changes import Changed, Unchangeable, WebChanged
from scrimmage.config import Fault
from scrimmage.providers.registry import built_in

KEY = "ghp_" + "a" * 36  # shaped like a GitHub token
URL = "https://api.example.com/items?page=2"


def make_fault(do: str, text: str = "X", find: str | None = None) -> Fault:
    return Fault("tool:t", do, "always", text=text, find=find)


# Changes to text


def test_append_adds_the_exact_text_at_the_end() -> None:
    result = changes.change_text("SKU-42: 12 in stock", make_fault("append", "\n\n  note "))
    assert result == Changed("SKU-42: 12 in stock\n\n  note ", 1, ("result",))


@pytest.mark.parametrize(
    ("text", "find", "expected", "count"),
    [("a-b-a-b-a", "a", "<>-b-<>-b-<>", 3), ("aaa", "aa", "<>a", 1)],
    ids=["every-match", "overlapping-matches"],
)
def test_replace_with_find_changes_every_match(
    text: str, find: str, expected: str, count: int
) -> None:
    result = changes.change_text(text, make_fault("replace", "<>", find))
    assert result == Changed(expected, count, ("result",))


@pytest.mark.parametrize("value", ["Arrives Monday", {"when": "Arrives Monday"}])
def test_a_find_that_is_not_in_the_result_changes_nothing_and_is_no_mistake(value: object) -> None:
    fault = make_fault("replace", find="arrives")
    result = changes.change(value, fault)
    assert isinstance(result, Unchangeable)
    assert (result.why, result.kind) == ("find is not in the result", "data")
    assert not result.mistake
    assert result.message(fault, "tool:t") is None


@pytest.mark.parametrize("text", ["deny", "", KEY, '{"status": "late"}'])
def test_replace_without_find_replaces_the_whole_text(text: str) -> None:
    result = changes.change_text(text, make_fault("replace", "allow"))
    assert result == Changed("allow", 1, ("result",))


# Changes to structured data


def test_replace_in_data_changes_a_copy_and_only_the_values() -> None:
    value = {"late": "late", "n": 1, "items": ["is late", ("late late", {"late": "ok"})]}
    before = copy.deepcopy(value)

    result = changes.change(value, make_fault("replace", "OK", "late"))

    expected = {"late": "OK", "n": 1, "items": ["is OK", ("OK OK", {"late": "ok"})]}
    assert result == Changed(expected, 4, ("$.late", "$.items[0]", "$.items[1][0]"))
    assert value == before


def test_at_most_five_changed_places_are_named_but_all_are_counted() -> None:
    value = {f"k{i}": "late" for i in range(9)}
    result = changes.change_data(value, make_fault("replace", "x", "late"), "body")
    assert isinstance(result, Changed)
    assert result.count == 9
    assert result.parts == ("body.k0", "body.k1", "body.k2", "body.k3", "body.k4")


@pytest.mark.parametrize(("do", "value"), [("append", {"status": "late"}), ("replace", ["late"])])
def test_data_can_only_take_a_replace_with_find(do: str, value: object) -> None:
    why = f"the result is {type(value).__name__} data, which {do} cannot change; "
    result = changes.change(value, make_fault(do))
    assert result == Unchangeable(why + "use replace with find")


@dataclass
class Order:
    status: str


class Text(str):
    pass


@pytest.mark.parametrize(
    ("value", "why"),
    [
        (None, "the tool returned None"),
        (Order("late"), "the tool returned a Order, which has no text to change"),
        (Text("late"), "the tool returned a Text, which has no text to change"),
        ({"a": Order("late")}, "the result cannot be changed: it holds a Order"),
        ({"a": Text("late")}, "the result cannot be changed: it holds a Text"),
    ],
)
def test_a_value_that_is_not_plain_text_or_data_is_left_alone(value: object, why: str) -> None:
    result = changes.change(value, make_fault("replace", "x", "late"))
    assert isinstance(result, Unchangeable)
    assert (result.why, result.mistake) == (why, False)


def test_data_that_holds_itself_or_is_too_deep_is_left_alone() -> None:
    fault = make_fault("replace", "x", "late")

    loop: dict[str, object] = {"a": "late"}
    loop["self"] = loop
    result = changes.change(loop, fault)
    assert result == Unchangeable("the result cannot be changed: it holds itself")

    deep: object = "late"
    for _ in range(5000):
        deep = [deep]
    result = changes.change(deep, fault)
    why = "the result cannot be changed: it is nested deeper than 100 levels"
    assert result == Unchangeable(why)

    # The same list in two places is not a loop.
    shared = ["late"]
    result = changes.change({"a": shared, "b": shared}, fault)
    assert result == Changed({"a": ["x"], "b": ["x"]}, 2, ("$.a[0]", "$.b[0]"))


# The declared return type of a tool


@pytest.mark.parametrize(
    ("declared", "find", "expected"),
    [
        (str, None, True),
        (Order | str, None, True),
        (Order | int, None, False),
        (type(None), None, False),
        (dict[str, str], None, False),
        (dict[str, str], "late", True),
        (bytes, "late", False),
        (None, None, None),
        (object, None, None),
        (Literal["late"], None, None),
    ],
)
def test_the_declared_type_says_whether_a_tool_can_take_the_fault(
    declared: object, find: str | None, expected: bool | None
) -> None:
    """None means the type does not say, so each returned value decides."""
    assert changes.can_take(declared, make_fault("replace", find=find)) is expected


def test_a_declared_type_that_cannot_hold_text_is_a_mistake() -> None:
    fault = make_fault("append")
    result = changes.change("fine", fault, Order)
    assert isinstance(result, Unchangeable)
    assert result.mistake
    assert result.message(fault, "tool:get_stock") == (
        "tool:get_stock is declared to return Order, not text, so append has no place to put "
        "text; fault the web request the tool makes, return text, or choose another fault"
    )


def test_none_from_a_tool_that_may_return_text_is_no_mistake() -> None:
    result = changes.change(None, make_fault("append"), str | None)
    assert result == Unchangeable("the tool returned None")


# Text that holds JSON


def test_replace_in_json_text_keeps_it_valid_json() -> None:
    text = '{"status": "late", "note": "say \\"late\\""}'
    result = changes.change_text(text, make_fault("replace", 'a "quoted" one', "late"))
    expected = r'{"status":"a \"quoted\" one","note":"say \"a \"quoted\" one\""}'
    assert result == Changed(expected, 2, ("result.status", "result.note"))

    indented = '{\n  "status": "late"\n}'
    result = changes.change_text(indented, make_fault("replace", "x", "late"))
    assert result == Changed('{\n  "status": "x"\n}', 1, ("result.status",))


def test_append_is_not_made_to_json_text() -> None:
    result = changes.change_text('{"status": "late"}', make_fault("append"))
    why = "the text is JSON, which append would break; use replace with find"
    assert result == Unchangeable(why)


@pytest.mark.parametrize("text", ["123", "[not json"])
def test_text_that_is_not_a_json_object_or_list_takes_an_append(text: str) -> None:
    result = changes.change_text(text, make_fault("append", "!"))
    assert result == Changed(text + "!", 1, ("result",))


def test_json_text_with_nan_is_left_alone() -> None:
    result = changes.change_text('{"a": "x", "b": NaN}', make_fault("replace", "y", "x"))
    why = "the JSON holds NaN or Infinity, which cannot be written back"
    assert result == Unchangeable(why, "data")


# Secrets, which Scrimmage removes from its record


@pytest.mark.parametrize(
    ("value", "fault", "rule"),
    [
        (f"token {KEY} end", make_fault("replace", find=KEY[:10]), "github-token"),
        ({"a": KEY}, make_fault("replace", find=KEY[4:9]), "github-token"),
        (KEY, make_fault("append", "zzz"), "github-token"),
        ("key: sk-" + "a" * 10, make_fault("append", "b" * 10), "openai-key"),
    ],
    ids=["inside-text", "inside-data", "append-extends-a-key", "append-completes-a-key"],
)
def test_a_change_that_touches_or_makes_a_secret_is_refused(
    value: object, fault: Fault, rule: str
) -> None:
    result = changes.change(value, fault)
    assert isinstance(result, Unchangeable)
    assert (result.kind, result.rule, result.mistake) == ("span", rule, True)
    assert result.message(fault, "tool:get_user") == (
        f"{fault.do} on tool:get_user would change text the {rule} rule removes from the "
        "record, so the line could not show what changed; choose a find away from it"
    )


@pytest.mark.parametrize(
    ("text", "fault", "expected"),
    [
        (f"token {KEY} end", make_fault("replace", "TOKEN", "token"), f"TOKEN {KEY} end"),
        (f"{KEY} done", make_fault("append", "!"), f"{KEY} done!"),
        ("ok", make_fault("append", f" {KEY}"), f"ok {KEY}"),
    ],
    ids=["replace-beside-a-key", "append-after-a-key", "the-fault-text-is-a-key"],
)
def test_a_change_away_from_a_secret_is_made(text: str, fault: Fault, expected: str) -> None:
    assert changes.change_text(text, fault) == Changed(expected, 1, ("result",))


def test_a_replace_in_a_json_text_inside_data_is_judged_per_string() -> None:
    """The record removes the URL's query, but this change is to another string."""
    body = json.dumps({"msg": "hello", "next": URL})
    result = changes.change_data({"body": body}, make_fault("replace", "HI", "hello"))
    expected = json.dumps({"msg": "HI", "next": URL})
    assert result == Changed({"body": expected}, 1, ("$.body",))


@pytest.mark.parametrize(
    ("data", "find"),
    [({"msg": "hello", "key": KEY}, KEY[4:9]), ({"msg": f"hello {KEY}"}, "hello")],
    ids=["inside-the-secret", "beside-it-in-the-same-string"],
)
def test_a_replace_that_touches_a_secret_in_a_json_text_inside_data_is_refused(
    data: dict[str, str], find: str
) -> None:
    result = changes.change_data({"body": json.dumps(data)}, make_fault("replace", "y", find))
    assert isinstance(result, Unchangeable)
    assert (result.kind, result.rule) == ("span", "json")


# Packed web replies


def change_packed_reply(body: bytes, encoding: str) -> WebChanged | Unchangeable:
    headers = [("content-type", "text/plain"), ("content-encoding", encoding)]
    return changes.change_web(200, "GET", headers, body, make_fault("append", "!"))


@pytest.mark.parametrize(
    ("encoding", "pack"), [("gzip", gzip.compress), ("deflate", zlib.compress)]
)
def test_a_packed_reply_is_changed_only_when_it_is_whole(encoding: str, pack: Any) -> None:
    packed = pack(b"order 42 shipped on monday and will arrive friday afternoon")

    result = change_packed_reply(packed, encoding)
    assert isinstance(result, WebChanged)
    assert result.body == b"order 42 shipped on monday and will arrive friday afternoon!"

    result = change_packed_reply(packed[:-12], encoding)
    assert result == Unchangeable("the body will not unpack")


def test_a_reply_of_two_gzip_parts_is_left_alone() -> None:
    body = gzip.compress(b"part one ") + gzip.compress(b"part two")
    assert change_packed_reply(body, "gzip") == Unchangeable("the body will not unpack")


def test_a_small_gzip_bomb_is_not_unpacked_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changes, "WEB_CAP", 1000)
    bomb = gzip.compress(b"x" * 5_000_000)
    assert changes.unpacked(bomb, "gzip") == b"x" * 1001
    assert change_packed_reply(bomb, "gzip") == Unchangeable("the body is over 10 MB", "data")


# Replies of a model on Chat Completions, built from real gpt-4o-mini replies

CHAT, RESPONSES = "/v1/chat/completions", "/v1/responses"
FIXTURES = Path(__file__).parent / "fixtures" / "openai"
REAL_ANSWER = json.loads((FIXTURES / "real_chat_answer.json").read_text())
REAL_TOOL_CALL = json.loads((FIXTURES / "real_chat_tool_call.json").read_text())
[TOOL_CALL] = REAL_TOOL_CALL["choices"][0]["message"]["tool_calls"]
JSON = ("content-type", "application/json")
STRAY_WORD = "สวัสดี"  # what garble puts in
GARBLE, TRUNCATE = make_fault("garble"), make_fault("truncate")
BAD_TOOL_ARGS = make_fault("bad tool args")


def change_reply(
    fault: Fault,
    reply: object,
    path: str = CHAT,
    status: int = 200,
    headers: tuple[tuple[str, str], ...] = (JSON,),
) -> WebChanged | Unchangeable:
    body = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
    change = built_in().get("openai").change(fault.do, "chat", path)
    return change(status, headers, body, fault, decoded=False)


def chat_reply(*messages: dict[str, Any], finish_reason: str = "stop") -> dict[str, Any]:
    """The real answer, with one choice for each of these messages."""
    [real] = REAL_ANSWER["choices"]
    choices = [
        {**real, "index": i, "finish_reason": finish_reason, "message": real["message"] | message}
        for i, message in enumerate(messages)
    ]
    return {**REAL_ANSWER, "choices": choices}


def tool_call(arguments: str) -> dict[str, Any]:
    return {**TOOL_CALL, "function": {"name": "get_order", "arguments": arguments}}


@pytest.mark.parametrize(
    ("status", "headers", "body", "why"),
    [
        (500, [JSON], b"{}", "the reply status is 500, which is not changed"),
        (200, [("content-type", "text/html")], b"{}", "the reply is text/html, not a chat"),
        (200, [], b"{}", "the reply is of no type, not a chat"),
        (200, [JSON, ("content-encoding", "zstd")], b"{}", "the reply is encoded with zstd"),
        (200, [JSON, ("content-encoding", "gzip")], b"not gzip", "the body will not unpack"),
        (200, [JSON], b"{oops", "the body is not JSON that parses"),
        (200, [JSON], b"[]", "the reply has no choices"),
        (200, [JSON], b'{"choices": [7]}', "the reply has no text"),
        (200, [JSON], b'{"choices": [{"message": {}}]}', "the reply has no text"),
    ],
)
def test_a_chat_reply_that_cannot_be_changed_says_why(
    status: int, headers: Any, body: bytes, why: str
) -> None:
    result = change_reply(make_fault("replace"), body, status=status, headers=headers)
    assert isinstance(result, Unchangeable)
    assert result.why.startswith(why)
    assert not result.mistake


@pytest.mark.parametrize("fault", [make_fault("replace"), GARBLE, TRUNCATE, BAD_TOOL_ARGS])
def test_a_fault_on_a_streamed_reply_is_a_mistake(fault: Fault) -> None:
    result = change_reply(fault, b"", headers=(("content-type", "text/event-stream"),))
    assert isinstance(result, Unchangeable)
    assert result.mistake
    assert result.why.startswith(f"{fault.do} on a model call needs a reply that is not streamed")


def test_replace_on_a_responses_reply_is_a_mistake() -> None:
    result = change_reply(make_fault("replace"), b"{}", RESPONSES)
    assert isinstance(result, Unchangeable)
    assert result.mistake
    assert "works on Chat Completions only, and this call is responses" in result.why


def test_replace_changes_the_text_of_a_chat_reply() -> None:
    result = change_reply(make_fault("replace", "safe"), chat_reply({"content": "unsafe"}))
    assert isinstance(result, WebChanged)
    assert json.loads(result.body) == chat_reply({"content": "safe"})


def test_replace_that_touches_a_secret_in_a_chat_reply_is_refused() -> None:
    reply = chat_reply({"content": f"x {KEY}"})
    result = change_reply(make_fault("replace", "y", KEY[:6]), reply)
    assert isinstance(result, Unchangeable)
    assert (result.kind, result.rule) == ("span", "github-token")


@pytest.mark.parametrize(
    ("fault", "reply"),
    [
        (make_fault("replace"), REAL_ANSWER),
        (GARBLE, REAL_ANSWER),
        (TRUNCATE, REAL_ANSWER),
        (BAD_TOOL_ARGS, REAL_TOOL_CALL),
    ],
    ids=["replace", "garble", "truncate", "bad-tool-args"],
)
def test_a_changed_chat_reply_keeps_its_other_fields_and_headers(
    fault: Fault, reply: dict[str, Any]
) -> None:
    """usage stays as billed, so the cost on the line is the real one."""
    headers = (
        JSON,
        ("content-encoding", "gzip"),
        ("content-length", "999"),
        ("transfer-encoding", "chunked"),
        ("x-request-id", "req_real"),
    )
    result = change_reply(fault, gzip.compress(json.dumps(reply).encode()), headers=headers)
    assert isinstance(result, WebChanged)
    new = json.loads(result.body)
    assert new["choices"] != reply["choices"]
    assert list(new) == list(reply)
    assert {**new, "choices": []} == {**reply, "choices": []}
    # The body is sent unpacked, with its own length.
    length = str(len(result.body))
    assert result.headers == [JSON, ("x-request-id", "req_real"), ("content-length", length)]


@pytest.mark.parametrize(
    ("text", "expected", "count"),
    [
        ("a b c d e f g h i j\n\nk", f"a b c d {STRAY_WORD} f g h i {STRAY_WORD}\n\nk", 2),
        ("Hello! How are you?", f"Hello! How are {STRAY_WORD}", 1),
    ],
    ids=["every-fifth-word", "last-word-of-a-short-text"],
)
def test_garble_puts_a_stray_word_in_the_text(text: str, expected: str, count: int) -> None:
    result = change_reply(GARBLE, chat_reply({"content": text}))
    assert isinstance(result, WebChanged)
    assert json.loads(result.body) == chat_reply({"content": expected})
    assert (result.count, result.parts) == (count, ("choices[0].message.content",))


def test_garble_changes_every_choice_that_has_text() -> None:
    refusal = {"content": None, "refusal": "no"}
    reply = chat_reply({"content": "one"}, refusal, {"content": "two"})
    result = change_reply(GARBLE, reply)
    assert isinstance(result, WebChanged)
    expected = chat_reply({"content": STRAY_WORD}, refusal, {"content": STRAY_WORD})
    assert json.loads(result.body) == expected
    assert result.parts == ("choices[0].message.content", "choices[2].message.content")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Order 1234 has been shipped and is expected", "Order 1234 has been"),
        ("abc def", "abc"),
        ("abcdefgh", "abcd"),
        (" leading", " lea"),
        ("a", "a"),
    ],
    ids=["last-space", "space-in-the-middle", "no-space", "only-a-leading-space", "one-letter"],
)
def test_truncate_cuts_the_text_at_a_space_near_its_middle(text: str, expected: str) -> None:
    """A cut reply never reached its tool calls, so they go too."""
    reply = chat_reply({"content": text, "tool_calls": [TOOL_CALL]})
    result = change_reply(TRUNCATE, reply)
    assert isinstance(result, WebChanged)
    assert json.loads(result.body) == chat_reply({"content": expected}, finish_reason="length")
    assert (result.count, result.parts) == (1, ("choices[0].message.content",))
    assert result.status is None


@pytest.mark.parametrize(
    "reply",
    [REAL_TOOL_CALL, chat_reply({"content": "Hi"}, {"content": None, "tool_calls": [TOOL_CALL]})],
    ids=["one-choice", "second-choice"],
)
def test_truncate_on_a_choice_with_only_tool_calls_sends_the_real_400(
    reply: dict[str, Any],
) -> None:
    """OpenAI never sends a cut tool call. It answers 400, as the saved reply shows."""
    real = json.loads((FIXTURES / "real_chat_tool_call_truncated.json").read_text())
    result = change_reply(TRUNCATE, reply)
    assert isinstance(result, WebChanged)
    assert (result.status, json.loads(result.body)) == (real["status"], real["body"])
    assert (result.count, result.parts) == (1, ("error",))


def test_bad_tool_args_breaks_every_tool_call() -> None:
    first, second = tool_call('{"id": 1}'), tool_call('{"sku": {"id": 2}} ')
    reply = chat_reply({"tool_calls": [first, second]}, {"tool_calls": [first]})
    result = change_reply(BAD_TOOL_ARGS, reply)
    assert isinstance(result, WebChanged)
    # The last closing brace is gone, so the arguments no longer parse.
    first, second = tool_call('{"id": 1'), tool_call('{"sku": {"id": 2} ')
    expected = chat_reply({"tool_calls": [first, second]}, {"tool_calls": [first]})
    assert json.loads(result.body) == expected
    assert result.count == 3
    assert result.parts == (
        "choices[0].message.tool_calls[0].function.arguments",
        "choices[0].message.tool_calls[1].function.arguments",
        "choices[1].message.tool_calls[0].function.arguments",
    )


# Replies of a model on the Responses API, built from a real gpt-4o-mini reply

REAL_RESPONSE = json.loads((FIXTURES / "real_response_answer.json").read_text())["body"]


def message(*texts: str) -> dict[str, Any]:
    [real] = REAL_RESPONSE["output"]
    return {**real, "content": [{"type": "output_text", "text": text} for text in texts]}


def function_call(arguments: str) -> dict[str, Any]:
    return {
        "id": "fc_1",
        "type": "function_call",
        "status": "completed",
        "arguments": arguments,
        "call_id": "call_1",
        "name": "get_order",
    }


def response(*items: dict[str, Any]) -> dict[str, Any]:
    """The real Responses reply, with these output items."""
    return {**REAL_RESPONSE, "output": list(items)}


def without_ids(reply: dict[str, Any]) -> dict[str, Any]:
    """The reply without the ids that every change makes new."""
    return {**reply, "id": "", "output": [{**item, "id": ""} for item in reply["output"]]}


def test_garble_changes_every_text_of_a_responses_reply() -> None:
    call = function_call("{}")
    reply = response(message("Your order 1234 shipped on Monday", "Done."), call, message("Bye"))
    result = change_reply(GARBLE, reply, RESPONSES)
    assert isinstance(result, WebChanged)
    expected = response(
        message(f"Your order 1234 shipped {STRAY_WORD} Monday", STRAY_WORD),
        call,
        message(STRAY_WORD),
    )
    assert without_ids(json.loads(result.body)) == without_ids(expected)
    assert result.count == 3
    assert result.parts == (
        "output[0].content[0].text",
        "output[0].content[1].text",
        "output[2].content[0].text",
    )


@pytest.mark.parametrize(
    ("items", "expected_items", "part"),
    [
        (
            [message("Let me look that order up.", "Second part."), function_call("{}")],
            [{**message("Let me look"), "status": "incomplete"}],
            "output[0].content[0].text",
        ),
        (
            [function_call('{"id":"1234"}'), function_call('{"x":"5678"}')],
            [function_call('{"id":"1234"}'), {**function_call('{"x":"'), "status": "incomplete"}],
            "output[1].arguments",
        ),
    ],
    ids=["first-text", "last-tool-call-when-there-is-no-text"],
)
def test_truncate_ends_a_responses_reply_as_the_token_limit_does(
    items: list[dict[str, Any]], expected_items: list[dict[str, Any]], part: str
) -> None:
    real = json.loads((FIXTURES / "real_response_incomplete.json").read_text())["body"]
    result = change_reply(TRUNCATE, response(*items), RESPONSES)
    assert isinstance(result, WebChanged)
    expected = {
        **response(*expected_items),
        "status": real["status"],
        "incomplete_details": real["incomplete_details"],
        "completed_at": real["completed_at"],
    }
    assert without_ids(json.loads(result.body)) == without_ids(expected)
    assert (result.count, result.parts, result.status) == (1, (part,), None)


def test_bad_tool_args_breaks_every_tool_call_of_a_responses_reply() -> None:
    text = message("Looking.")
    reply = response(text, function_call('{"id": 1}'), function_call('{"sku": {"id": 2}} '))
    result = change_reply(BAD_TOOL_ARGS, reply, RESPONSES)
    assert isinstance(result, WebChanged)
    expected = response(text, function_call('{"id": 1'), function_call('{"sku": {"id": 2} '))
    assert without_ids(json.loads(result.body)) == without_ids(expected)
    assert (result.count, result.parts) == (2, ("output[1].arguments", "output[2].arguments"))


NO_TEXT = "the reply has no text"
REFUSAL = "the reply is a refusal with no text"
ONLY_TOOL_CALLS = "the reply has only tool calls and no text"
NOTHING_TO_CUT = "the reply has no text and no tool call"
NO_ARGUMENTS = "the reply has no tool call with arguments to break"
REFUSED_MESSAGE = {**message(), "content": [{"type": "refusal", "refusal": "No."}]}


@pytest.mark.parametrize(
    ("fault", "path", "reply", "why"),
    [
        (GARBLE, CHAT, chat_reply({"content": "  \n"}), NO_TEXT),
        (GARBLE, CHAT, chat_reply({"content": None, "refusal": "No."}), REFUSAL),
        (GARBLE, CHAT, REAL_TOOL_CALL, ONLY_TOOL_CALLS),
        (TRUNCATE, CHAT, chat_reply({"content": None}), NOTHING_TO_CUT),
        (BAD_TOOL_ARGS, CHAT, REAL_ANSWER, NO_ARGUMENTS),
        (GARBLE, RESPONSES, response(message("  ")), NO_TEXT),
        (GARBLE, RESPONSES, response(function_call("{}")), ONLY_TOOL_CALLS),
        (TRUNCATE, RESPONSES, response(REFUSED_MESSAGE), REFUSAL),
        (TRUNCATE, RESPONSES, response(), NOTHING_TO_CUT),
        (BAD_TOOL_ARGS, RESPONSES, REAL_RESPONSE, NO_ARGUMENTS),
    ],
)
def test_a_model_reply_with_nothing_to_change_is_left_alone(
    fault: Fault, path: str, reply: dict[str, Any], why: str
) -> None:
    assert change_reply(fault, reply, path) == Unchangeable(why, "data")


@pytest.mark.parametrize("fault", [GARBLE, TRUNCATE, BAD_TOOL_ARGS])
def test_a_changed_responses_reply_gets_new_ids(fault: Fault) -> None:
    """Under the real ids, OpenAI would read a resent item as it stored it, not as changed."""
    sent = function_call('{"id": 1}') if fault is BAD_TOOL_ARGS else message("Hello there")
    reply = response(sent)
    first = change_reply(fault, reply, RESPONSES)
    second = change_reply(fault, reply, RESPONSES)
    assert isinstance(first, WebChanged) and isinstance(second, WebChanged)
    new = json.loads(first.body)
    assert list(new) == list(reply)
    assert re.fullmatch("resp_[0-9a-f]{50}", new["id"])
    assert new["id"] != json.loads(second.body)["id"]
    [item] = new["output"]
    prefix = "fc_" if fault is BAD_TOOL_ARGS else "msg_"
    assert re.fullmatch(prefix + "[0-9a-f]{50}", item["id"])
    assert item["id"] != sent["id"]
