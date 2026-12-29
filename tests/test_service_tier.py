"""Tests of service tiers, which a provider sells at prices of their own.

A call is held at the tier its request names and costs the tier its reply names.
"""

import json
from importlib import resources
from pathlib import Path

import jsonschema
import pytest

import config_cases
from scrimmage import config, plan, provider_openai
from scrimmage.prices import Rates
from test_http_gate import BODY, URL, Budget, Server, client, gated, install, make_plan

__all__ = ["gated"]  # pytest finds this fixture by its name

# Dollars per million tokens, for input and output.
FLEX = Rates(500.0, 1000.0)
PRIORITY = Rates(2000.0, 4000.0)
STANDARD = Rates(1000.0, 2000.0, tiers=(("flex", FLEX), ("priority", PRIORITY)))
# Over 100 input tokens, the long prices are dearer than the priority tier.
LONG = Rates(3000.0, 6000.0)
WITH_LONG = Rates(1000.0, 2000.0, above=100, long=LONG, tiers=(("priority", PRIORITY),))
USAGE = {"prompt_tokens": 1000, "completion_tokens": 10}


def dollars(rates: Rates, input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * rates.input + output_tokens * rates.output) / 1_000_000


def call_model(
    request: bytes,
    reply_tier: str | None = None,
    rates: Rates = STANDARD,
    setting: str | None = None,
) -> tuple[float, dict[str, object]]:
    """Make one call. Return the dollars held for it and its line in the record."""
    budget = Budget(limit=1000.0)
    prices = (("gpt-4o-mini", rates),)
    sink, _ = install(make_plan(budget=1000.0, prices=prices, service_tier=setting), budget)
    reply = {"choices": [], "usage": USAGE}
    if reply_tier is not None:
        reply["service_tier"] = reply_tier
    client(Server(json.dumps(reply).encode())).post(URL, content=request)
    return budget.ledger.reserved, sink.lines[0]


def request_on(tier: str | None) -> bytes:
    request = {**BODY, "max_tokens": 10}
    if tier is not None:
        request["service_tier"] = tier
    return json.dumps(request).encode()


# What a call costs


@pytest.mark.parametrize(
    ("request_tier", "reply_tier", "expected"),
    [
        (None, "default", STANDARD),
        (None, "auto", STANDARD),
        (None, None, STANDARD),
        (None, "priority", PRIORITY),
        ("priority", "flex", FLEX),
        # With no tier in the reply, the call costs the tier it was held at.
        ("priority", None, PRIORITY),
    ],
)
def test_a_call_costs_the_tier_its_reply_names(
    gated: None, request_tier: str | None, reply_tier: str | None, expected: Rates
) -> None:
    _, line = call_model(request_on(request_tier), reply_tier)
    assert line["cost_usd"] == pytest.approx(dollars(expected, 1000, 10))
    assert line["cost_estimated"] is False
    assert "unpriced_tier" not in line


@pytest.mark.parametrize(("rates", "dearest"), [(STANDARD, PRIORITY), (WITH_LONG, LONG)])
def test_a_tier_with_no_price_costs_the_dearest_price_of_the_model(
    gated: None, rates: Rates, dearest: Rates
) -> None:
    _, line = call_model(request_on(None), "turbo", rates)
    assert line["cost_usd"] == pytest.approx(dollars(dearest, 1000, 10))
    assert line["cost_estimated"] is True
    assert line["unpriced_tier"] == "turbo"


@pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.2-sol"])
@pytest.mark.parametrize("input_tokens", [1000, 300_000])
def test_an_ultrafast_call_costs_at_least_three_times_the_standard_price(
    model: str, input_tokens: int
) -> None:
    rates = provider_openai.price(model, {})
    assert rates is not None
    ultrafast = provider_openai.cost(input_tokens, 10, rates.at("ultrafast"))
    assert ultrafast >= 3 * provider_openai.cost(input_tokens, 10, rates)


@pytest.mark.parametrize(
    "reply",
    [
        'data: {"service_tier": "flex"}\n\ndata: [DONE]\n\n',
        '{"response": {"service_tier": "flex"}}',
        'data: {"response": {"service_tier": "flex"}}\n\n',
    ],
    ids=["chat stream", "responses", "responses stream"],
)
def test_the_tier_is_read_from_every_kind_of_reply(reply: str) -> None:
    assert provider_openai.usage(reply.encode()).tier == "flex"


# What a call holds in the budget


@pytest.mark.parametrize(
    ("request_tier", "setting", "expected"),
    [
        (None, None, STANDARD),
        ("priority", None, PRIORITY),
        ("flex", "priority", FLEX),
        (None, "priority", PRIORITY),
        ("auto", "priority", PRIORITY),
        ("turbo", None, STANDARD),
    ],
)
def test_a_call_is_held_at_the_tier_of_its_request_then_of_the_settings(
    gated: None, request_tier: str | None, setting: str | None, expected: Rates
) -> None:
    request = request_on(request_tier)
    held, _ = call_model(request, setting=setting)
    # Before the call, four bytes of the request count as one token.
    assert held == pytest.approx(dollars(expected, len(request) // 4, 10))


def test_the_service_tier_setting_is_never_added_to_the_request(gated: None) -> None:
    install(make_plan(service_tier="priority"))
    server = Server()
    request = request_on(None)
    client(server).post(URL, content=request)
    assert [sent.content for sent in server.requests] == [request]


# The settings

SETTINGS = (
    config_cases.AGENT
    + 'service_tier = "priority"\n'
    + '\n[agent.prices."gpt-4o-mini"]\ninput = 1000\noutput = 2000\n'
    + '\n[agent.prices."gpt-4o-mini".tiers.flex]\ninput = 500\noutput = 1000\n'
    + config_cases.TEST
)
ONLY_FLEX = Rates(1000.0, 2000.0, tiers=(("flex", FLEX),))


def plan_from(folder: Path) -> plan.Plan:
    """Return the plan the agent's process gets."""
    (folder / "scrimmage.toml").write_text(SETTINGS)
    loaded = config.load(folder / "scrimmage.toml")
    sent = plan.plan_for(loaded, plan.rows(loaded)[0], "run-1").to_json()
    schema = json.loads(resources.files("scrimmage").joinpath("schemas/plan.v1.json").read_text())
    jsonschema.validate(sent, schema)
    return plan.Plan.from_json(sent)


def test_the_tier_settings_reach_the_agents_process(tmp_path: Path) -> None:
    received = plan_from(tmp_path)
    assert received.service_tier == "priority"
    assert dict(received.prices) == {"gpt-4o-mini": ONLY_FLEX}


def test_a_teams_price_takes_no_tier_from_its_price_file(tmp_path: Path) -> None:
    (tmp_path / "scrimmage-runs").mkdir()
    (tmp_path / "scrimmage-runs" / "prices.toml").write_text(
        '[openai]\nurl = "https://example.test/prices"\nas_of = "2026-11-20"\n'
        '[openai.models."gpt-4o-mini"]\ninput = 7\noutput = 7\n'
        '[openai.models."gpt-4o-mini".tiers.priority]\ninput = 9\noutput = 9\n'
    )
    team = dict(plan_from(tmp_path).prices_for("openai"))
    assert provider_openai.price("gpt-4o-mini", team) == ONLY_FLEX
