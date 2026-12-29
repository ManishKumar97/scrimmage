"""The fake Anthropic server answers the anthropic library as the tests that use it expect."""

from collections.abc import Callable
from typing import Any

import anthropic
import pytest

from fakes.anthropic_server import FakeAnthropic, Reply

MODEL = "claude-haiku-5-5"
QUESTION = {"role": "user", "content": "What is the weather in Paris?"}


def client_for(fake: FakeAnthropic) -> anthropic.Anthropic:
    return anthropic.Anthropic(base_url=fake.base_url, api_key="test", max_retries=0)


def ask(fake: FakeAnthropic, *messages: Any, model: str = MODEL) -> Any:
    return client_for(fake).messages.create(model=model, max_tokens=64, messages=list(messages))


def test_a_conversation_gets_one_reply_per_turn(
    fake_anthropic: Callable[..., FakeAnthropic],
) -> None:
    fake = fake_anthropic(["real_tool_use", "real_answer|doc_refusal"])
    first = ask(fake, QUESTION)
    assert first.stop_reason == "tool_use"
    (tool_call,) = first.content
    assert (tool_call.name, tool_call.input) == ("get_weather", {"city": "Paris"})

    asked = {"role": "assistant", "content": first.content}
    result = {"type": "tool_result", "tool_use_id": tool_call.id, "content": "Sunny, 22 C"}
    second = ask(fake, QUESTION, asked, {"role": "user", "content": [result]})
    assert second.stop_reason == "end_turn"
    assert (second.usage.input_tokens, second.usage.output_tokens) == (16, 17)

    # The reply after the bar is for a conversation whose tool failed.
    failed = {**result, "content": "The service is down", "is_error": True}
    second = ask(fake, QUESTION, asked, {"role": "user", "content": [failed]})
    assert second.stop_reason == "refusal"
    assert fake.paths == ["/v1/messages"] * 3


def test_a_saved_stream_is_sent_as_a_stream(fake_anthropic: Callable[..., FakeAnthropic]) -> None:
    fake = fake_anthropic(["real_stream_tool_use"])
    messages: Any = [QUESTION]
    with client_for(fake).messages.stream(model=MODEL, max_tokens=64, messages=messages) as stream:
        content_type = stream.response.headers["content-type"]
        final: Any = stream.get_final_message()
    assert content_type == "text/event-stream"
    assert final.stop_reason == "tool_use"
    assert final.content[-1].input == {"city": "Paris"}
    assert (final.usage.input_tokens, final.usage.output_tokens) == (376, 50)


def test_a_saved_error_is_sent_with_its_status(
    fake_anthropic: Callable[..., FakeAnthropic],
) -> None:
    fake = fake_anthropic(["real_error_401"])
    with pytest.raises(anthropic.AuthenticationError) as caught:
        ask(fake, QUESTION)
    body: Any = caught.value.body
    assert body["error"]["type"] == "authentication_error"
    assert caught.value.request_id == "req_fake_scrimmage"


def test_counting_tokens_and_a_model_rule_have_replies_of_their_own(
    fake_anthropic: Callable[..., FakeAnthropic],
) -> None:
    rules = {"claude-guard": lambda request: Reply("real_answer")}
    fake = fake_anthropic([], count_tokens="real_count_tokens", by_model=rules)
    messages: Any = [QUESTION]
    count = client_for(fake).messages.count_tokens(model=MODEL, messages=messages)
    assert count.input_tokens == 15
    assert ask(fake, QUESTION, model="claude-guard").stop_reason == "end_turn"
    assert fake.paths == ["/v1/messages/count_tokens", "/v1/messages"]


def test_a_request_with_no_reply_is_an_error_that_is_kept() -> None:
    fake = FakeAnthropic(["real_answer"])
    fake.start()
    try:
        with pytest.raises(anthropic.InternalServerError):
            client_for(fake).post("/v1/other", cast_to=object, body={})
        with pytest.raises(anthropic.InternalServerError):
            ask(fake, QUESTION, {"role": "assistant", "content": "Sunny."}, QUESTION)
    finally:
        fake.stop()
    assert fake.errors == ["no fixture serves /v1/other", "no reply for turn 2"]
