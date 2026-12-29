"""Tests of cached input tokens, which a provider sells at a lower price.

A call is held at the full price, because nobody knows before it what the cache will serve.
"""

import json
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import config_cases
from conftest import EXAMPLE_FAULT, Project
from fakes.openai_server import FIXTURES, FakeOpenAI
from scrimmage import config, plan, provider_openai
from scrimmage.errors import ConfigError
from scrimmage.prices import Rates
from test_http_gate import BODY, URL, Budget, Server, client, gated, install, make_plan

__all__ = ["gated"]  # pytest finds this fixture by its name


def check_schema(document: object, name: str) -> None:
    schema = json.loads(resources.files("scrimmage").joinpath("schemas", name).read_text())
    jsonschema.validate(document, schema)


# Reading the cached count of a reply


def test_the_cached_count_is_read_from_a_responses_stream() -> None:
    used = provider_openai.usage((FIXTURES / "response_stream_cached.sse").read_bytes())
    assert (used.input, used.cached, used.known) == (2048, 1024, True)


@pytest.mark.parametrize(
    "details",
    [
        {"cached_tokens": 101},  # more than the input
        {"cached_tokens": -1},
        {"cached_tokens": 1.5},
        {"cached_tokens": "64"},
        {"cached_tokens": True},
        {"cached_tokens": None},
        [1],
    ],
)
def test_a_cached_count_that_makes_no_sense_is_read_as_zero(details: object) -> None:
    usage = {"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": details}
    used = provider_openai.usage(json.dumps({"usage": usage}).encode())
    assert (used.input, used.cached, used.known) == (100, 0, True)


# What a call holds and costs


@pytest.mark.parametrize(
    ("cached_price", "cost"),
    [
        # 512 new tokens at $1000 a million, 1536 cached tokens and 10 output tokens at $2000.
        (250.0, 0.512 + 0.384 + 0.02),
        (0.0, 0.512 + 0.02),
        # With no cached price, a cached token costs the full price.
        (None, 0.512 + 1.536 + 0.02),
    ],
)
def test_a_call_is_held_at_the_full_price_and_costs_the_cached_price(
    gated: None, cached_price: float | None, cost: float
) -> None:
    budget = Budget(limit=1000.0)
    prices = (("gpt-4o-mini", Rates(1000.0, 2000.0, cached_price)),)
    sink, _ = install(make_plan(budget=1000.0, prices=prices), budget)
    request = json.dumps({**BODY, "max_tokens": 10}).encode()
    reply = (FIXTURES / "chat_answer_cached.json").read_bytes()
    client(Server(reply)).post(URL, content=request)

    # Before the call, four bytes of the request count as one token.
    assert budget.ledger.reserved == pytest.approx((len(request) // 4 * 1000 + 10 * 2000) / 1e6)
    assert sink.lines[0]["cost_usd"] == pytest.approx(cost)
    assert sink.lines[0]["tokens"] == {"input": 2048, "output": 10, "cached": 1536}


@pytest.mark.slow
def test_the_record_and_the_report_show_the_cached_price(
    project: Project, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    project.edit(
        'function = "acme.agent:answer"',
        'function = "acme.rag:answer_if_asked"\nruns = 1\nmax_cost_usd = 1000\n'
        "prices = {gpt-4o-mini = {input = 1000, cached_input = 250, output = 2000}}",
    )
    project.edit(EXAMPLE_FAULT, "")
    result = project.test(fake_openai(["chat_answer_cached"]))

    [lines] = result.records()
    [model_line] = [line for line in lines if line.get("kind") == "model"]
    check_schema(model_line, "record.v1.json")
    assert model_line["tokens"] == {"input": 2048, "output": 10, "cached": 1536}
    assert model_line["cost_usd"] == pytest.approx(0.916)
    assert result.summaries()[0]["cost_usd"] == pytest.approx(0.916)
    assert "model calls cost $0.9160 of a budget of $1000" in result.out
    [row] = [line for line in result.out.splitlines() if line.startswith("order-status")]
    assert "0.91600" in row


# The setting


def load_with_price(folder: Path, price: str) -> config.Config:
    settings = folder / "scrimmage.toml"
    settings.write_text(config_cases.agent(f"prices = {{acme = {price}}}\n"))
    return config.load(settings)


@pytest.mark.parametrize(
    ("price", "sent_price", "rates"),
    [
        (
            "{input = 0.6, cached_input = 0.3, output = 0.7}",
            {"input": 0.6, "output": 0.7, "cached_input": 0.3},
            Rates(0.6, 0.7, 0.3),
        ),
        ("{input = 0.6, output = 0.7}", {"input": 0.6, "output": 0.7}, Rates(0.6, 0.7)),
    ],
    ids=["cached price", "no cached price"],
)
def test_a_teams_cached_price_reaches_the_agents_process(
    tmp_path: Path, price: str, sent_price: dict[str, float], rates: Rates
) -> None:
    loaded = load_with_price(tmp_path, price)
    sent: dict[str, Any] = plan.plan_for(loaded, plan.rows(loaded)[0], "run-1").to_json()
    check_schema(sent, "plan.v1.json")
    assert sent["budget"]["prices"] == {"acme": sent_price}
    assert plan.Plan.from_json(sent).prices == (("acme", rates),)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("-1", "must be a number of dollars, 0 or more, got -1"),
        ("nan", "must be a number of dollars, 0 or more, got nan"),
        ("0.7", "0.7 is above input, 0.6"),
    ],
)
def test_a_bad_cached_price_is_refused(tmp_path: Path, value: str, message: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_with_price(tmp_path, f"{{input = 0.6, cached_input = {value}, output = 0.7}}")
    assert f"[agent] prices acme cached_input: {message}" in str(caught.value)
