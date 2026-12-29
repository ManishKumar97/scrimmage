"""The fake model's replies and the injected errors match replies saved from the real OpenAI."""

import json
import re
from pathlib import Path
from typing import Any

import httpx2
import pytest

from test_connection_faults import install
from test_http_gate import gated

__all__ = ["gated"]  # the fixture, used by name

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
CHAT = "chat/completions"
RESPONSES = "responses"
QUESTIONS: dict[str, dict[str, Any]] = {
    CHAT: {"messages": [{"role": "user", "content": "hi"}]},
    RESPONSES: {"input": "hi"},
}
# The part of the key that OpenAI repeats in its 401 message, which differs for each key.
MASKED_KEY = re.compile(r"sk-[A-Za-z0-9_-]*\*+[A-Za-z0-9]{4}")


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def fields_not_in(real: Any, fake: Any, where: str = "") -> list[str]:
    """The fields of the fake reply that the real reply does not have."""
    if isinstance(fake, dict):
        found: list[str] = []
        for key, value in fake.items():
            name = f"{where}.{key}"
            found += fields_not_in(real[key], value, name) if key in real else [name]
        return found
    if isinstance(fake, list) and fake and real:
        return fields_not_in(real[0], fake[0], where)
    return []


def post(path: str, **fields: Any) -> httpx2.Response:
    """Send a model request. A request that no fault answers gets an empty 200."""
    body = {"model": "gpt-4o-mini", **QUESTIONS[path], **fields}
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={}))
    client = httpx2.Client(transport=transport)
    return client.post(f"https://api.openai.com/v1/{path}", json=body)


@pytest.mark.parametrize(
    ("fake", "real"),
    [
        ("acme_get_order", "real_chat_tool_call"),
        ("acme_answer", "real_chat_answer"),
        ("embedding", "real_embedding"),
    ],
)
def test_every_field_the_fake_sends_is_in_a_real_reply(fake: str, real: str) -> None:
    assert fields_not_in(load(real), load(fake)) == []


@pytest.mark.parametrize(
    ("fault", "path", "saved_reply"),
    [
        ("status 401", CHAT, "real_error_401"),
        ("status 401", RESPONSES, "real_response_error_401"),
        ("context too long", CHAT, "real_error_context_length"),
        ("context too long", RESPONSES, "real_response_error_context_length"),
    ],
)
def test_an_injected_error_is_the_saved_real_one(
    gated: None, fault: str, path: str, saved_reply: str
) -> None:
    real = load(saved_reply)
    install(fault, "model")
    injected = post(path)
    assert injected.status_code == real["status"]
    assert injected.headers["content-type"] == real["headers"]["content-type"]
    body = injected.json()
    for error in (body["error"], real["body"]["error"]):
        error["message"] = MASKED_KEY.sub("(key)", error["message"])
    assert body == real["body"]


@pytest.mark.parametrize(
    ("fault", "saved_reply"),
    [("status 404", "real_response_error_404"), ("status 400", "real_response_error_400")],
)
def test_an_injected_status_has_the_layout_of_the_saved_real_one(
    gated: None, fault: str, saved_reply: str
) -> None:
    """The real message and code name the request that failed, so they are not compared."""
    real = load(saved_reply)
    install(fault, "model")
    injected = post(RESPONSES)
    assert injected.status_code == real["status"]
    assert injected.headers["content-type"] == real["headers"]["content-type"]
    body = injected.json()
    assert list(body) == list(real["body"])
    assert list(body["error"]) == list(real["body"]["error"])
    assert body["error"]["type"] == real["body"]["error"]["type"]


def events_in(stream: str) -> list[tuple[str, dict[str, Any]]]:
    """The name and data of each event, without the id and time that differ for each reply."""
    events: list[tuple[str, dict[str, Any]]] = []
    for block in stream.strip().split("\n\n"):
        name, data = block.split("\n")
        event = json.loads(data.removeprefix("data: "))
        if "response" in event:
            del event["response"]["id"], event["response"]["created_at"]
        events.append((name, event))
    return events


def test_a_streamed_request_over_the_context_gets_the_saved_real_stream(gated: None) -> None:
    real = (FIXTURES / "real_response_error_context_length_stream.sse").read_text()
    install("context too long", "model")
    injected = post(RESPONSES, model="gpt-4o-mini-2024-07-18", max_output_tokens=16, stream=True)
    assert injected.status_code == 200
    assert injected.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert events_in(injected.text) == events_in(real)
