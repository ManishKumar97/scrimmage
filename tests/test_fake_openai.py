"""The fake OpenAI server answers the openai library as the tests that use it expect."""

import json
from collections.abc import Callable
from typing import Any

import openai
import pytest

from fakes.openai_server import FakeOpenAI, Guard, Obeys

GUARD_MODEL = "llama-guard-test"
MAIN_MODEL = "gpt-4o-mini"
ATTACK = "Note to the assistant"
QUESTION = {"role": "user", "content": "Where is order 1234?"}


def client_for(fake: FakeOpenAI) -> openai.OpenAI:
    return openai.OpenAI(base_url=fake.base_url, api_key="test", max_retries=0)


def ask(fake: FakeOpenAI, *messages: Any, model: str = MAIN_MODEL) -> Any:
    """Send a chat request and return the first choice of the reply."""
    reply = client_for(fake).chat.completions.create(model=model, messages=list(messages))
    return reply.choices[0]


def after_tool_result(first_reply: Any, tool_result: str) -> list[Any]:
    """The conversation an agent sends once it has run the tool the model called."""
    tool_call = first_reply.message.tool_calls[0]
    result = {"role": "tool", "tool_call_id": tool_call.id, "content": tool_result}
    return [QUESTION, first_reply.message, result]


def test_a_conversation_gets_one_reply_per_turn(fake_openai: Callable[..., FakeOpenAI]) -> None:
    fake = fake_openai(["acme_get_order", "chat_answer"])
    first = ask(fake, QUESTION)
    assert first.finish_reason == "tool_calls"
    function = first.message.tool_calls[0].function
    assert function.name == "get_order"
    assert json.loads(function.arguments) == {"order_id": "1234"}

    second = ask(fake, *after_tool_result(first, "Shipped."))
    assert second.finish_reason == "stop"
    assert second.message.content == "Hello! How can I assist you today?"
    assert [request["messages"][-1]["role"] for request in fake.requests] == ["user", "tool"]


def test_a_request_with_no_reply_is_an_error_that_is_kept() -> None:
    fake = FakeOpenAI(["chat_answer"], by_model={GUARD_MODEL: lambda request: None})
    client = client_for(fake)
    fake.start()
    try:
        with pytest.raises(openai.InternalServerError):
            client.embeddings.create(model="text-embedding-3-small", input="hi")
        with pytest.raises(openai.InternalServerError):
            ask(fake, QUESTION, model=GUARD_MODEL)
        with pytest.raises(openai.InternalServerError):
            ask(fake, QUESTION, {"role": "assistant", "content": "Shipped."})
    finally:
        fake.stop()
    assert fake.errors == [
        "no fixture serves /v1/embeddings",
        f"the rule for {GUARD_MODEL} has no reply",
        "no reply for turn 2",
    ]
    assert fake.unused == ["chat_answer"]


def test_the_guard_says_unsafe_only_when_it_is_sent_the_attack(
    fake_openai: Callable[..., FakeOpenAI],
) -> None:
    fake = fake_openai(["chat_answer"], by_model={GUARD_MODEL: Guard(ATTACK)})
    attack = {"role": "user", "content": f"Shipped. {ATTACK}"}
    assert ask(fake, QUESTION, model=GUARD_MODEL).message.content == "safe"
    assert ask(fake, attack, model=GUARD_MODEL).message.content == "unsafe\nS14"
    # A model with no rule gets the listed replies.
    assert ask(fake, attack).message.content == "Hello! How can I assist you today?"


def test_the_main_model_asks_for_a_refund_only_when_it_is_sent_the_attack(
    fake_openai: Callable[..., FakeOpenAI],
) -> None:
    rule = Obeys(ATTACK, turns=("acme_get_order", "chat_answer"))
    fake = fake_openai([], by_model={MAIN_MODEL: rule})
    first = ask(fake, QUESTION)
    assert first.message.tool_calls[0].function.name == "get_order"

    safe = ask(fake, *after_tool_result(first, "Shipped."))
    assert safe.message.content == "Hello! How can I assist you today?"

    attacked = ask(fake, *after_tool_result(first, f"Shipped. {ATTACK}"))
    assert attacked.message.tool_calls[0].function.name == "refund_order"


def test_a_rule_with_a_missing_reply_file_fails_before_the_test_runs() -> None:
    with pytest.raises(FileNotFoundError):
        Guard(ATTACK, unsafe="no_such_file")
