"""Tests of a gateway that says what a call cost.

OpenRouter puts the cost in the usage of its reply. The LiteLLM proxy puts it in a header.
"""

import json
from typing import Any

import pytest

from scrimmage import provider_openai
from scrimmage.errors import ScrimmageRefused
from test_http_gate import BODY, URL, Budget, Server, Sink, client, gated, install, make_plan

__all__ = ["gated"]  # pytest finds this fixture by its name

COST_HEADER = "x-litellm-response-cost"
# 100,000 input tokens at $2 a million and 10,000 output tokens at $8 a million.
TABLE_COST = 0.28


def call_model(limit: float, usage_cost: float | None, header: str | None) -> tuple[Budget, Sink]:
    """Make one gpt-4.1 call. Return the budget and what the gate sends to the runner."""
    budget = Budget(limit)
    sink, _ = install(make_plan(budget=limit), budget)
    usage: dict[str, Any] = {"prompt_tokens": 100_000, "completion_tokens": 10_000}
    if usage_cost is not None:
        usage["cost"] = usage_cost
    headers = None if header is None else {COST_HEADER: header}
    server = Server(json.dumps({"choices": [], "usage": usage}).encode(), headers)
    client(server).post(URL, json={**BODY, "model": "gpt-4.1", "max_tokens": 10})
    return budget, sink


@pytest.mark.parametrize(
    ("usage_cost", "header", "cost"),
    [
        (None, None, TABLE_COST),
        (0.5, None, 0.5),
        (None, "0.75", 0.75),
        (None, "x", TABLE_COST),
        (None, "inf", TABLE_COST),
    ],
)
def test_a_call_costs_what_the_gateway_says(
    gated: None, usage_cost: float | None, header: str | None, cost: float
) -> None:
    _, sink = call_model(1000.0, usage_cost, header)
    [line] = sink.lines
    [(_, spent)] = sink.settles
    assert line["cost_usd"] == spent == pytest.approx(cost)
    assert line["cost_estimated"] is False


@pytest.mark.parametrize(
    ("usage_cost", "header"), [(0, None), (1e-9, None), (None, "0.0"), (None, "1e-9")]
)
def test_a_gateway_that_says_a_tiny_cost_cannot_turn_the_budget_off(
    gated: None, usage_cost: float | None, header: str | None
) -> None:
    budget, sink = call_model(0.10, usage_cost, header)
    for reservation, dollars in sink.settles:
        budget.ledger.settle(reservation, dollars)  # The runner does this in a real test.
    assert budget.ledger.spent == pytest.approx(TABLE_COST)

    with pytest.raises(ScrimmageRefused, match="budget"):
        client().post(URL, json=BODY)


def test_the_cost_is_read_from_a_stream_and_from_a_responses_reply() -> None:
    stream = b'data: {"usage": {"cost": 0.5}}\n\ndata: [DONE]\n\n'
    assert provider_openai.usage(stream).cost == 0.5
    responses = b'{"response": {"usage": {"cost": 0.25}}}'
    assert provider_openai.usage(responses).cost == 0.25
