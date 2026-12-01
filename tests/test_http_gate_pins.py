"""Small pins on the httpx2 gate: each fails when one of its lines is changed, and nothing else
in this file is more than what that line does."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from model_gate import GUARD, URL, Gate, Provider, ask, completion, guard
from scrimmage import http_gate, state
from scrimmage.budget import Ledger
from scrimmage.config import Fault, ModelHost
from scrimmage.decide import MISTAKE_REFUSAL
from scrimmage.errors import ScrimmageMockError, ScrimmageRefused
from scrimmage.prices import Rates
from scrimmage.providers.base import definition_key

FIXTURES = Path(__file__).parent / "fixtures" / "openai"
CHAT = f"{URL}/chat/completions"
BODY: dict[str, Any] = {"model": GUARD, "messages": [{"role": "user", "content": "hi"}]}
MESSAGES = "https://api.anthropic.com/v1/messages"
ANTHROPIC_REPLY = {
    "type": "message",
    "model": "claude-a",
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 5, "output_tokens": 5},
}
SPEEDY_A = Rates(1.0, 5.0, tiers=(("fast", Rates(6.0, 30.0)),))
FREE = ((GUARD, Rates(0.0, 0.0)),)


@pytest.fixture(autouse=True)
def gated() -> Iterator[None]:
    yield
    state.install(None)


def post(provider: Provider, body: dict[str, Any] | None = None, **kw: Any) -> httpx2.Response:
    client = httpx2.Client(transport=httpx2.MockTransport(provider), **kw)
    return client.post(CHAT, json=body or BODY)


# What a call settles when it cost nothing.


def test_a_call_that_costs_nothing_settles_zero_dollars() -> None:
    gate = Gate(prices=FREE)
    assert ask(guard(Provider(gate.events))) == "unsafe\nS14"
    assert gate.sink.settles == [(1, 0.0)]


def test_a_redirect_off_the_model_hosts_of_a_free_model_settles_zero_dollars() -> None:
    gate = Gate(prices=FREE)
    away = Provider(
        gate.events,
        lambda request: httpx2.Response(
            307, headers={"location": "http://localhost:9000/v1/chat/completions"}
        ),
    )
    with pytest.raises(ScrimmageRefused, match="which is not a model host"):
        post(away, follow_redirects=True)
    assert gate.sink.settles == [(1, 0.0)]
    assert gate.line["cost_usd"] == 0.0


def test_a_call_that_fails_after_it_was_sent_settles_what_it_could_have_cost() -> None:
    gate = Gate(prices=FREE)

    def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadError("reset", request=request)

    with pytest.raises(httpx2.ReadError):
        post(Provider(gate.events, broken))
    assert gate.sink.settles == [(1, 0.0)]
    assert gate.line["cost_usd"] == 0.0


def test_a_reply_that_cannot_be_priced_settles_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kw: object) -> float:
        raise ValueError("arithmetic")

    monkeypatch.setattr(http_gate, "record", broken)
    gate = Gate()
    assert ask(guard(Provider(gate.events))) == "unsafe\nS14"  # the agent's call went on
    assert gate.sink.settles == [(1, 0.0)]
    assert (gate.line["cost_usd"], gate.line["cost_estimated"]) == (None, False)


# A carried fault that is slow, in a plan of two faults.


def test_slow_waits_for_the_fault_that_decided_the_call_not_the_first_fault() -> None:
    other = Fault("model", "status 500", "always", model="another-model")
    gate = Gate(other, Fault("model", "slow 0.3s", "always", model=GUARD))
    assert ask(guard(Provider(gate.events))) == "unsafe\nS14"
    line = gate.line
    assert line["fault"] == {"do": "slow 0.3s", "when": "always", "n": 1}
    assert line["slowed_ms"] >= 290  # type: ignore[operator]


# A request that chains to a reply a fault made.

RESPONSES = f"{URL}/responses"
REAL_RESPONSE = json.loads((FIXTURES / "real_response_answer.json").read_text())["body"]


def chained(faults: tuple[Fault, ...]) -> tuple[Gate, list[dict[str, Any]]]:
    """Two Responses calls, the second chained to the id of the first reply, which the first
    call's fault made up. Returns the gate and the second call's line."""
    gate = Gate(*faults)
    provider = Provider(gate.events, lambda r: httpx2.Response(200, json=REAL_RESPONSE))
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    first = client.post(RESPONSES, json={"model": GUARD, "input": "Where is order 1234?"})
    made = first.json()["id"]
    assert made != REAL_RESPONSE["id"]
    body = {"model": GUARD, "input": "And 5678?", "previous_response_id": made}
    with pytest.raises(ScrimmageMockError, match="asks OpenAI to look up resp_"):
        client.post(RESPONSES, json=body)
    assert len(provider.sent) == 1  # the chained request is never sent
    return gate, [x for x in gate.sink.lines if x.get("kind") == "model"]


def test_a_chained_request_that_a_fault_also_decided_says_the_fault_did_nothing() -> None:
    _, [first, second] = chained((Fault("model", "garble", "always", model=GUARD),))
    assert first["action"] == "fault"
    assert second["unchanged"]["do"] == "garble"  # type: ignore[index]
    assert "asks OpenAI to look up resp_" in second["unchanged"]["why"]  # type: ignore[index]
    assert (second["action"], second["reason"]) == ("refused", MISTAKE_REFUSAL)
    assert "asks OpenAI to look up resp_" in str(second["mistake"])  # the test's mistake


def test_a_chained_request_that_no_fault_decided_has_no_fault_to_clear() -> None:
    _, [first, second] = chained((Fault("model", "garble", "call 1", model=GUARD),))
    assert first["action"] == "fault"
    assert "unchanged" not in second
    assert (second["action"], second["reason"]) == ("refused", MISTAKE_REFUSAL)
    assert "asks OpenAI to look up resp_" in str(second["mistake"])  # the test's mistake


def test_a_request_chained_to_a_reply_no_fault_made_goes_on() -> None:
    gate = Gate(Fault("model", "garble", "call 1", model=GUARD))
    provider = Provider(gate.events, lambda r: httpx2.Response(200, json=REAL_RESPONSE))
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    client.post(RESPONSES, json={"model": GUARD, "input": "Hi"})
    body = {"model": GUARD, "input": "More", "previous_response_id": "resp_" + "1" * 50}
    assert client.post(RESPONSES, json=body).status_code == 200
    assert len(provider.sent) == 2


# The probe: the first model request that offers tools ends the run, and says what it offered.


def tool(name: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def with_tools(*names: str) -> dict[str, Any]:
    return {**BODY, "tools": [tool(n) for n in names]}


def probing() -> tuple[Gate, Provider]:
    gate = Gate(probe=True)
    return gate, Provider(gate.events)


# The probe lists every gated function with an offered tool's name, and other test modules in
# the same worker gate their own get_order, so these tests offer names nothing else uses.
def test_the_probe_stops_at_a_request_that_offers_tools_and_names_them() -> None:
    gate, provider = probing()
    with pytest.raises(ScrimmageRefused, match="scrimmage init --probe stops"):
        post(provider, with_tools("probe_pin_order_zz"))
    [note, line] = gate.sink.lines
    assert note["notice"] == "probe"
    assert note["tools"] == [{"name": "probe_pin_order_zz", "paths": [], "adapter": False}]
    assert note["stopped_at"] == "model:openai POST /v1/chat/completions"
    assert (line["action"], line["reason"]) == ("refused", "probe")
    assert provider.sent == []  # refused before it was sent


def test_the_probe_lets_a_request_with_no_tools_through_unsent() -> None:
    gate, provider = probing()
    answer = post(provider)
    assert answer.status_code == 200 and provider.sent == []  # a canned reply, nothing sent
    [line] = gate.sink.lines
    assert (line["action"], line["probe_pass"]) == ("mock", 1)


def test_a_model_request_with_the_probe_off_is_not_stopped() -> None:
    gate = Gate()
    gate.run.listed.add("get_order")
    provider = Provider(gate.events)
    assert post(provider, with_tools("get_order")).status_code == 200
    assert len(provider.sent) == 1


def test_the_probe_says_which_offered_tools_an_adapter_checked_and_which_a_handoff_covers() -> None:
    gate, provider = probing()
    gate.run.adapted.add("probe_pin_order_zz")
    gate.run.gates["probe_pin_order_zz"] = "langchain"
    gate.run.process.handoffs["probe_pin_transfer_zz"] = {definition_key(None, {"type": "object"})}
    gate.run.process.handoff_gate = "openai-agents"
    gate.run.process.team_handoffs.add("probe_pin_transfer_zz")
    with pytest.raises(ScrimmageRefused):
        offered = with_tools("probe_pin_order_zz", "probe_pin_transfer_zz", "unlisted_tool_zz")
        post(provider, offered)
    [note, _] = gate.sink.lines
    assert note["tools"] == [
        {"name": "probe_pin_order_zz", "paths": [], "adapter": True, "gate": "langchain"},
        {
            "name": "probe_pin_transfer_zz",
            "paths": [],
            "adapter": True,
            "gate": "openai-agents",
            "handoff": True,
            "team_code": True,
        },
        {"name": "unlisted_tool_zz", "paths": [], "adapter": False},
    ]


# Tools the provider runs: a hosted server that can write, and one that cannot be budgeted.

HOSTED = {
    "model": GUARD,
    "input": "hi",
    "tools": [{"type": "mcp", "server_label": "orders", "server_url": "https://mcp.acme.test"}],
}
ANTHROPIC_HOST = (ModelHost("api.anthropic.com", "anthropic"),)
CODE = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "hi"}],
    "tools": [{"type": "code_execution_20250522", "name": "code_execution"}],
}


def test_a_hosted_server_that_can_write_is_refused_unsent_until_it_is_listed() -> None:
    gate = Gate()
    provider = Provider(gate.events)
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    with pytest.raises(ScrimmageRefused, match="the hosted MCP server 'orders'") as raised:
        client.post(RESPONSES, json=HOSTED)
    assert 'add "hosted:mcp/orders" to [agent] real if it is safe' in str(raised.value)
    assert provider.sent == []
    assert (gate.line["action"], gate.line["reason"]) == ("refused", "hosted")


def test_a_hosted_server_that_is_listed_as_real_is_sent() -> None:
    gate = Gate(real=("hosted:mcp/orders",))
    provider = Provider(gate.events, lambda r: httpx2.Response(200, json=REAL_RESPONSE))
    assert (
        httpx2.Client(transport=httpx2.MockTransport(provider))
        .post(RESPONSES, json=HOSTED)
        .is_success
    )
    assert len(provider.sent) == 1


def test_a_tool_the_provider_bills_by_a_meter_no_reply_reports_is_refused_unsent() -> None:
    gate = Gate(hosts=ANTHROPIC_HOST)
    provider = Provider(gate.events)
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    with pytest.raises(ScrimmageRefused) as raised:
        client.post("https://api.anthropic.com/v1/messages", json=CODE)
    assert str(raised.value).endswith(
        "the model request offers code_execution_20250522, which Scrimmage cannot budget: "
        "code execution is billed by container time, which a reply does not report, so a "
        "budget cannot count it; offer it with web_search_20260209 or web_fetch_20260209 or "
        "later, where it is free"
    )
    assert provider.sent == []
    assert (gate.line["action"], gate.line["reason"]) == ("refused", "unmetered_tool")


def test_two_tools_that_cannot_be_budgeted_are_named_together_and_their_reason_once() -> None:
    gate = Gate(hosts=ANTHROPIC_HOST)
    again = {"type": "code_execution_20250825", "name": "code_execution"}
    body = {**CODE, "tools": [*CODE["tools"], again]}  # type: ignore[misc]
    client = httpx2.Client(transport=httpx2.MockTransport(Provider(gate.events)))
    with pytest.raises(ScrimmageRefused) as raised:
        client.post("https://api.anthropic.com/v1/messages", json=body)
    said = str(raised.value)
    assert "offers code_execution_20250522, code_execution_20250825, which" in said
    assert said.count("billed by container time") == 1


# What a recording run keeps of a web reply's content type.


def recorded_type(headers: dict[str, str]) -> object:
    gate = Gate(record=True)
    provider = Provider(
        gate.events, lambda r: httpx2.Response(200, content=b"plain", headers=headers)
    )
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    client.get("https://inventory.acme.internal/stock")
    line = next(x for x in gate.sink.lines if x.get("kind") == "http")
    return line["recorded"]["content_type"]


def test_a_recorded_web_reply_keeps_its_content_type() -> None:
    assert recorded_type({"content-type": "text/csv; charset=utf-8"}) == "text/csv; charset=utf-8"


def test_a_recorded_web_reply_with_no_content_type_keeps_none() -> None:
    assert recorded_type({}) is None


def test_a_secret_in_a_recorded_content_type_is_redacted() -> None:
    sk = "sk-" + "a1B2c3D4" * 4
    kept = recorded_type({"content-type": f"text/plain; note={sk}"})
    assert isinstance(kept, str) and sk not in kept and kept.startswith("text/plain")


# A request's own fields reach the reply or the hold that is made from it.


def sent(gate: Gate, body: dict[str, Any], reply: Any = None, path: str = CHAT) -> httpx2.Response:
    answer = reply or (lambda r: httpx2.Response(200, json=completion()))
    client = httpx2.Client(transport=httpx2.MockTransport(Provider(gate.events, answer)))
    return client.post(path, content=json.dumps(body).encode())


def test_a_built_refusal_is_made_for_the_model_the_request_names() -> None:
    gate = Gate(Fault("model", "refuse", "always", model=GUARD))
    reply = sent(gate, BODY).json()
    assert reply["model"] == GUARD
    assert reply["choices"][0]["message"]["refusal"] is None
    assert reply["choices"][0]["message"]["content"]


def test_a_refusal_for_a_structured_output_request_fills_the_refusal_field() -> None:
    gate = Gate(Fault("model", "refuse", "always", model=GUARD))
    schema = {"type": "json_schema", "json_schema": {"name": "r", "schema": {"type": "object"}}}
    reply = sent(gate, {**BODY, "response_format": schema}).json()
    message = reply["choices"][0]["message"]
    assert message["content"] is None and message["refusal"]


def test_a_built_unknown_tool_call_names_a_tool_made_from_the_one_offered() -> None:
    gate = Gate(Fault("model", "unknown tool", "always", model=GUARD))
    gate.run.listed.add("get_order")
    reply = sent(gate, with_tools("get_order")).json()
    [call] = reply["choices"][0]["message"]["tool_calls"]
    assert call["function"]["name"] == "get_order_v2"


def test_the_probes_canned_reply_is_made_for_the_model_the_request_names() -> None:
    gate = Gate(probe=True)
    reply = sent(gate, BODY).json()
    assert reply["model"] == GUARD and reply["choices"][0]["message"]["content"]


def test_a_streamed_responses_request_over_the_context_gets_a_failed_stream() -> None:
    gate = Gate(Fault("model", "context too long", "always", model=GUARD))
    reply = sent(gate, {"model": GUARD, "input": "hi", "stream": True}, path=RESPONSES)
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert "response.failed" in reply.text and "context_length_exceeded" in reply.text


def test_a_responses_request_over_the_context_that_is_not_streamed_gets_a_400() -> None:
    gate = Gate(Fault("model", "context too long", "always", model=GUARD))
    reply = sent(gate, {"model": GUARD, "input": "hi"}, path=RESPONSES)
    assert reply.status_code == 400
    assert reply.json()["error"]["code"] == "context_length_exceeded"


def test_a_400_to_a_request_built_from_a_garbled_reply_is_marked_the_agents_own() -> None:
    """The marker the garble leaves holds the request that got the reply, so the next turn,
    which holds that request's messages and the reply, is found to carry it."""
    gate = Gate(Fault("model", "garble", "call 1", model=GUARD))
    first = sent(gate, BODY).json()["choices"][0]["message"]
    again = {**BODY, "messages": [*BODY["messages"], first, {"role": "user", "content": "more"}]}
    rejected = httpx2.Response(400, json={"error": {"message": "bad request", "type": "invalid"}})
    sent(gate, again, lambda r: rejected)
    lines = [x for x in gate.sink.lines if x.get("kind") == "model"]
    assert [x["action"] for x in lines] == ["fault", "real"]
    assert lines[1]["after_reply_fault"] is True


def test_a_request_that_sets_its_output_limit_is_held_for_that_many_tokens() -> None:
    gate = Gate()
    sent(gate, {**BODY, "max_tokens": 10})
    sent(gate, BODY)
    set_limit, default = gate.budget.reserved
    reserve = gate.run.plan.reserve_output_tokens
    assert default - set_limit == pytest.approx((reserve - 10) * 2.0 / 1e6, rel=0.01)


def test_a_hold_too_big_for_the_budget_names_the_limit_the_request_set() -> None:
    gate = Gate()
    gate.budget.ledger = Ledger(0.0001)
    with pytest.raises(ScrimmageRefused):
        sent(gate, {**BODY, "max_tokens": 100000})
    assert gate.line["budget"]["max_tokens"] == 100000  # type: ignore[index]


def test_a_web_search_tool_is_held_for_its_fee_times_its_max_uses() -> None:
    cheap = Rates(0.0001, 0.0001)
    gate = Gate(hosts=(), prices=(("claude-a", cheap),))
    body = {
        "model": "claude-a",
        "max_tokens": 16,
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
    }
    sent(gate, body, lambda r: httpx2.Response(200, json=ANTHROPIC_REPLY), MESSAGES)
    assert gate.budget.reserved[0] == pytest.approx(3 * 0.01, abs=1e-5)


@pytest.mark.parametrize(
    ("asked", "entry", "first", "then"),
    [("fast", None, (6.0, 30.0), (1.0, 5.0)), (None, "fast", (1.0, 5.0), (6.0, 30.0))],
    ids=["fast then standard", "standard then fast"],
)
def test_each_attempt_of_a_fallback_is_settled_at_the_speed_the_request_gives_it(
    asked: str | None, entry: str | None, first: tuple[float, float], then: tuple[float, float]
) -> None:
    """The reply does not say the speed of an attempt: it is read from the request, which the
    gate hands the provider with the reply."""
    gate = Gate(hosts=(), prices=(("claude-a", SPEEDY_A),))
    attempts = [
        {"type": "message", "model": "claude-a", "input_tokens": 5, "output_tokens": 0},
        {"type": "fallback_message", "model": "claude-a", "input_tokens": 5, "output_tokens": 50},
    ]
    usage = {"input_tokens": 5, "output_tokens": 50, "iterations": attempts}
    reply = {"type": "message", "model": "claude-a", "usage": usage}
    body: dict[str, Any] = {
        "model": "claude-a",
        "max_tokens": 100,
        "fallbacks": [{"model": "claude-a", "speed": entry}],
        "messages": [{"role": "user", "content": "hi"}],
    }
    if asked is not None:
        body["speed"] = asked
    sent(gate, body, lambda r: httpx2.Response(200, json=reply), MESSAGES)
    expected = (5 * first[0] + 5 * then[0] + 50 * then[1]) / 1e6
    assert gate.sink.settles[0][1] == pytest.approx(expected)


def test_the_probe_does_not_stop_at_a_web_request() -> None:
    gate, provider = probing()
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    assert client.get("https://orders.acme.internal/orders").status_code == 200
    assert len(provider.sent) == 1
    assert [x.get("notice") for x in gate.sink.lines] == [None]
    assert gate.sink.lines[0]["action"] == "real"


def test_the_probe_says_why_it_stopped_at_a_request_that_offers_no_tools() -> None:
    gate, provider = probing()
    with pytest.raises(ScrimmageRefused):
        post(provider, {**BODY, "stream": True})
    [note, _] = gate.sink.lines
    assert (note["why"], note["tools"], note["passed"]) == ("streamed", [], 0)


def test_the_probe_stops_for_good_after_it_let_five_requests_with_no_tools_through() -> None:
    gate, provider = probing()
    for _ in range(http_gate.PROBE_PASS_LIMIT):
        assert post(provider).status_code == 200
    with pytest.raises(ScrimmageRefused):
        post(provider)
    note = next(x for x in gate.sink.lines if x.get("notice") == "probe")
    assert (note["why"], note["passed"]) == ("limit", http_gate.PROBE_PASS_LIMIT)
    assert provider.sent == []


def test_the_probe_says_when_it_could_not_read_the_body_it_stopped_at() -> None:
    gate, provider = probing()
    client = httpx2.Client(transport=httpx2.MockTransport(provider))
    with pytest.raises(ScrimmageRefused):
        client.post(CHAT, content=b"not json")
    [note, _] = gate.sink.lines
    assert (note["unreadable"], note["tools"]) == (True, [])
    assert "why" not in note
