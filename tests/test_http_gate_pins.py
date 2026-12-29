"""Rare model calls at the httpx gate that no other test file covers."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from model_gate import GUARD, URL, Gate, Provider, ask, guard
from scrimmage import http_gate, state
from scrimmage.config import Fault, ModelHost
from scrimmage.errors import ScrimmageMockError, ScrimmageRefused
from scrimmage.prices import Rates

CHAT = f"{URL}/chat/completions"
RESPONSES = f"{URL}/responses"
REAL_RESPONSE = json.loads(
    (Path(__file__).parent / "fixtures" / "openai" / "real_response_answer.json").read_text()
)["body"]
FREE = ((GUARD, Rates(0.0, 0.0)),)


@pytest.fixture(autouse=True)
def gated() -> Iterator[None]:
    """Ends the run a test started."""
    yield
    state.install(None)


def client(provider: Provider, **settings: Any) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(provider), **settings)


# What a call takes from the budget.


def test_a_call_to_a_free_model_takes_nothing_from_the_budget() -> None:
    gate = Gate(prices=FREE)
    ask(guard(Provider(gate.events)))
    assert gate.sink.settles == [(1, 0.0)]


def test_a_refused_redirect_from_a_free_model_takes_nothing_from_the_budget() -> None:
    gate = Gate(prices=FREE)
    redirect = httpx2.Response(307, headers={"location": "http://localhost:9000/v1"})
    provider = Provider(gate.events, lambda request: redirect)
    with pytest.raises(ScrimmageRefused, match="which is not a model host"):
        client(provider).post(CHAT, json={"model": GUARD, "messages": []})
    assert gate.sink.settles == [(1, 0.0)]
    assert gate.line["cost_usd"] == 0.0


def test_a_call_whose_cost_cannot_be_worked_out_costs_what_it_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object) -> float:
        raise ValueError

    monkeypatch.setattr(http_gate, "record", fail)
    gate = Gate()
    assert ask(guard(Provider(gate.events))) == "unsafe\nS14"
    [held] = gate.budget.reserved
    assert held > 0
    assert gate.sink.settles == [(1, held)]
    assert (gate.line["cost_usd"], gate.line["cost_estimated"]) == (held, True)


# Faults.


def test_slow_waits_as_long_as_the_fault_that_matches_the_call_says() -> None:
    other = Fault("model", "status 500", "always", model="another-model")
    gate = Gate(other, Fault("model", "slow 0.3s", "always", model=GUARD))
    ask(guard(Provider(gate.events)))
    assert gate.line["fault"] == {"do": "slow 0.3s", "when": "always", "n": 1}
    assert gate.line["slowed_ms"] >= 290


@pytest.mark.parametrize(
    ("when", "fault_due"), [("always", True), ("call 1", False)], ids=["fault due", "no fault due"]
)
def test_a_refused_follow_up_to_a_garbled_reply_names_a_fault_only_if_one_was_due(
    when: str, fault_due: bool
) -> None:
    gate = Gate(Fault("model", "garble", when, model=GUARD))
    provider = Provider(gate.events, lambda request: httpx2.Response(200, json=REAL_RESPONSE))
    http = client(provider)
    garbled = http.post(RESPONSES, json={"model": GUARD, "input": "Where is order 1234?"}).json()
    follow_up = {"model": GUARD, "input": "And 5678?", "previous_response_id": garbled["id"]}
    with pytest.raises(ScrimmageMockError, match="asks OpenAI to look up resp_"):
        http.post(RESPONSES, json=follow_up)
    assert len(provider.sent) == 1
    refused = gate.sink.lines[-1]
    assert refused["action"] == "refused"
    assert "asks OpenAI to look up resp_" in refused["mistake"]
    assert ("unchanged" in refused) is fault_due


def test_a_stream_that_fails_as_too_long_is_sent_as_an_event_stream() -> None:
    gate = Gate(Fault("model", "context too long", "always", model=GUARD))
    request = {"model": GUARD, "input": "hi", "stream": True}
    reply = client(Provider(gate.events)).post(RESPONSES, json=request)
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert "context_length_exceeded" in reply.text


# Tools that run at the provider.


def test_tools_that_cannot_be_budgeted_are_all_named_and_the_reason_is_given_once() -> None:
    gate = Gate(hosts=(ModelHost("api.anthropic.com", "anthropic"),))
    provider = Provider(gate.events)
    kinds = ["code_execution_20250522", "code_execution_20250825"]
    body = {
        "model": "claude-sonnet-4-5",
        "max_tokens": 16,
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": kind, "name": "code_execution"} for kind in kinds],
    }
    with pytest.raises(ScrimmageRefused) as error:
        client(provider).post("https://api.anthropic.com/v1/messages", json=body)
    message = str(error.value)
    assert f"offers {', '.join(kinds)}, which Scrimmage cannot budget" in message
    assert message.count("billed by container time") == 1
    assert provider.sent == []


# The content type that a recording run keeps of a web reply.


def recorded_content_type(headers: dict[str, str]) -> str | None:
    gate = Gate(record=True)
    reply = httpx2.Response(200, content=b"plain", headers=headers)
    provider = Provider(gate.events, lambda request: reply)
    client(provider).get("https://inventory.acme.internal/stock")
    return gate.sink.lines[-1]["recorded"]["content_type"]


def test_a_web_reply_with_no_content_type_is_recorded_with_none() -> None:
    assert recorded_content_type({}) is None


def test_a_secret_in_a_content_type_is_not_recorded() -> None:
    secret = "sk-" + "a1B2c3D4" * 4
    recorded = recorded_content_type({"content-type": f"text/plain; note={secret}"})
    assert recorded is not None
    assert recorded.startswith("text/plain")
    assert secret not in recorded


# scrimmage init --probe, which stops the agent at its first model request that offers tools.


def test_the_probe_answers_a_request_with_no_tools_itself() -> None:
    gate = Gate(probe=True)
    provider = Provider(gate.events)
    reply = client(provider).post(CHAT, json={"model": GUARD, "messages": []})
    assert reply.status_code == 200
    assert reply.json()["model"] == GUARD
    assert provider.sent == []
    assert gate.line["action"] == "mock"


def test_the_probe_lets_the_agent_read_from_the_web() -> None:
    gate = Gate(probe=True)
    provider = Provider(gate.events)
    reply = client(provider).get("https://orders.acme.internal/orders")
    assert reply.status_code == 200
    assert len(provider.sent) == 1


def test_the_probe_says_when_it_cannot_read_the_request_it_stopped_at() -> None:
    gate = Gate(probe=True)
    provider = Provider(gate.events)
    http = client(provider)
    http.post(CHAT, json={"model": GUARD, "messages": []})
    with pytest.raises(ScrimmageRefused):
        http.post(CHAT, content=b"not json")
    [notice] = [line for line in gate.sink.lines if line.get("notice") == "probe"]
    assert notice["unreadable"] is True
    assert notice["tools"] == []
    assert notice["passed"] == 1  # the first request, which offered no tools
    assert "why" not in notice
    assert provider.sent == []
