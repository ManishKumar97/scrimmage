"""Tests of long prices, the higher prices some models charge for a call with a long prompt.

A call with more input tokens than `above` pays the long prices for every token.
"""

import json
import tomllib
from importlib import resources
from pathlib import Path
from typing import Any

import httpx2
import jsonschema
import pytest

import config_cases
from scrimmage import cli, config, plan, prices, prices_update
from scrimmage.errors import ConfigError
from scrimmage.prices import Rates
from test_http_gate import BODY, Budget, client, gated, install, make_plan, post_sync

__all__ = ["gated"]  # A fixture the tests use by name.

# Dollars per million tokens, for input, output and cached input.
LONG = Rates(2000.0, 3000.0, 1000.0)
FLEX_LONG = Rates(900.0, 1500.0, 450.0)
FLEX = Rates(500.0, 1000.0, 250.0, above=1000, long=FLEX_LONG)
PRIORITY = Rates(4000.0, 8000.0, 2000.0)
NORMAL = Rates(
    1000.0, 2000.0, 500.0, above=1000, long=LONG, tiers=(("flex", FLEX), ("priority", PRIORITY))
)


@pytest.mark.parametrize(
    ("tier", "input_tokens", "expected"),
    [
        ("default", 1000, NORMAL),
        ("default", 1001, LONG),
        ("flex", 1000, FLEX),
        ("flex", 1001, FLEX_LONG),
        ("priority", 1001, PRIORITY),  # This tier has no long prices.
    ],
)
def test_a_reply_over_the_threshold_costs_the_long_prices_for_every_token(
    gated: None, tier: str, input_tokens: int, expected: Rates
) -> None:
    sink, _ = install(make_plan(budget=1000.0, prices=(("gpt-4o-mini", NORMAL),)))
    usage = {
        "prompt_tokens": input_tokens,
        "completion_tokens": 10,
        "prompt_tokens_details": {"cached_tokens": 100},
    }
    reply = {"choices": [], "usage": usage, "service_tier": tier}
    post_sync(lambda _: httpx2.Response(200, json=reply))

    assert expected.cached_input is not None
    dollars = (
        (input_tokens - 100) * expected.input + 100 * expected.cached_input + 10 * expected.output
    ) / 1_000_000
    assert sink.lines[0]["cost_usd"] == round(dollars, 8)


@pytest.mark.parametrize(("tokens_over", "expected"), [(0, NORMAL), (1, LONG)])
def test_a_request_over_the_threshold_holds_the_long_prices(
    gated: None, tokens_over: int, expected: Rates
) -> None:
    request = json.dumps({**BODY, "max_tokens": 10}).encode()
    input_tokens = len(request) // 4  # The estimate Scrimmage makes before it sends a request.
    rates = Rates(1000.0, 2000.0, above=input_tokens - tokens_over, long=LONG)
    budget = Budget(limit=1000.0)
    sink, _ = install(make_plan(budget=1000.0, prices=(("gpt-4o-mini", rates),)), budget)
    client().post("https://api.openai.com/v1/chat/completions", content=request)

    dollars = (input_tokens * expected.input + 10 * expected.output) / 1_000_000
    assert budget.ledger.reserved == pytest.approx(dollars)
    # The reply used 10 input tokens and 5 output tokens, so the call costs the normal prices.
    assert sink.lines[0]["cost_usd"] == (10 * 1000 + 5 * 2000) / 1_000_000


PRICE_FILE = '[openai]\nurl = "https://example.test/prices"\nas_of = "2026-11-20"\n'
# The same tables work in a price file and in scrimmage.toml.
MODEL = '[{table}."gpt-5.5"]\ninput = 5\noutput = 30\ncached_input = 0.5\n'
LONG_TABLE = '[{table}."gpt-5.5".long]\n'
MODEL_LONG = MODEL + LONG_TABLE
FLEX_TIER = '[{table}."gpt-5.5".tiers.flex]\ninput = 2.5\noutput = 15\n'
FLEX_TIER_LONG = '[{table}."gpt-5.5".tiers.flex.long]\n'
ALL_TABLES = (
    (MODEL_LONG + "above = 272000\ninput = 10\noutput = 45\ncached_input = 1\n")
    + FLEX_TIER
    # A long price may equal the normal price.
    + (FLEX_TIER_LONG + "above = 272000\ninput = 2.5\noutput = 15\n")
)
ALL_RATES = Rates(
    5.0,
    30.0,
    0.5,
    above=272000,
    long=Rates(10.0, 45.0, 1.0),
    tiers=(("flex", Rates(2.5, 15.0, above=272000, long=Rates(2.5, 15.0))),),
)


def read_price_file(tables: str) -> dict[str, Rates]:
    text = PRICE_FILE + tables.format(table="openai.models")
    return dict(prices.parse(text, "the file").models("openai"))


def write_settings(folder: Path, tables: str) -> Path:
    settings = folder / "scrimmage.toml"
    agent_prices = tables.format(table="agent.prices")
    settings.write_text(config_cases.AGENT + agent_prices + config_cases.TEST)
    return settings


def matches_schema(document: Any, name: str) -> bool:
    schema = json.loads(resources.files("scrimmage").joinpath("schemas", name).read_text())
    return jsonschema.Draft202012Validator(schema).is_valid(document)


def test_a_price_file_may_set_long_prices_for_a_model_and_a_tier() -> None:
    assert read_price_file(ALL_TABLES) == {"gpt-5.5": ALL_RATES}


def test_long_prices_in_scrimmage_toml_reach_the_agents_process(tmp_path: Path) -> None:
    settings = write_settings(tmp_path, ALL_TABLES)
    assert matches_schema(tomllib.loads(settings.read_text()), "scrimmage-toml.v1.json")

    loaded = config.load(settings)
    sent = plan.plan_for(loaded, plan.rows(loaded)[0], "run-1").to_json()
    assert matches_schema(sent, "plan.v1.json")
    assert dict(plan.Plan.from_json(sent).prices) == {"gpt-5.5": ALL_RATES}


def test_check_json_shows_the_long_prices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["check", "--json", str(write_settings(tmp_path, ALL_TABLES))]) == 0
    shown = json.loads(capsys.readouterr().out)["summary"]["prices"]["gpt-5.5"]
    assert (shown["long"]["above"], shown["long"]["input"]) == (272000, 10.0)
    assert shown["tiers"]["flex"]["long"]["output"] == 15.0


@pytest.mark.parametrize(
    ("tables", "setting", "problem"),
    [
        (MODEL_LONG + "input = 10\noutput = 45\n", "long above", "expected a whole number"),
        (MODEL_LONG + "above = 0\ninput = 10\noutput = 45\n", "long above", "expected"),
        (MODEL_LONG + "above = 9.0\ninput = 10\noutput = 45\n", "long above", "expected"),
        (MODEL_LONG + "above = true\ninput = 10\noutput = 45\n", "long above", "expected"),
        (MODEL_LONG + "above = 9\noutput = 45\n", "long input", "expected dollars"),
        (MODEL_LONG + "above = 9\ninput = 4\noutput = 45\n", "long input", "4 is below the 5"),
        (MODEL_LONG + "above = 9\ninput = 10\noutput = 29\n", "long output", "29 is below the 30"),
        (
            MODEL_LONG + "above = 9\ninput = 10\noutput = 45\ncached_input = 0.4\n",
            "long cached_input",
            "0.4 is below the 0.5",
        ),
        (
            # A price the long table leaves out is its input price.
            MODEL + "cache_write_30m = 8\n" + LONG_TABLE + "above = 9\ninput = 7\noutput = 45\n",
            "long cache_write_30m",
            "7 is below the 8",
        ),
        (
            MODEL + FLEX_TIER + FLEX_TIER_LONG + "above = 9\ninput = 2\noutput = 22\n",
            "tiers flex long input",
            "2 is below the 2.5",
        ),
        (
            # A price file may not go under 0.001, so its long prices cannot either.
            '[{table}."gpt-5.5"]\ninput = 0.001\noutput = 0.001\n'
            + (LONG_TABLE + "above = 9\ninput = 0.0005\noutput = 0.001\n"),
            "long input",
            "0.0005 is below the 0.001",
        ),
        (MODEL + "above = 9\n", "gpt-5.5 above", "unknown setting"),
        (MODEL + FLEX_TIER + "above = 9\n", "tiers flex above", "unknown setting"),
        (
            (MODEL_LONG + "above = 9\ninput = 10\noutput = 45\n")
            + '[{table}."gpt-5.5".long.long]\nabove = 99\ninput = 11\noutput = 46\n',
            "long long",
            "unknown setting",
        ),
        (
            (MODEL_LONG + "above = 9\ninput = 10\noutput = 45\n")
            + '[{table}."gpt-5.5".long.tiers.flex]\ninput = 1\noutput = 1\n',
            "long tiers",
            "unknown setting",
        ),
    ],
)
def test_a_mistake_in_long_prices_is_refused(
    tables: str, setting: str, problem: str, tmp_path: Path
) -> None:
    with pytest.raises(ConfigError) as caught:
        read_price_file(tables)
    message = caught.value.problems[0]
    assert f"{setting}: {problem}" in message
    assert "(line 4)" in message

    # In scrimmage.toml the schema finds some of these, in its own words.
    with pytest.raises(ConfigError) as caught:
        config.load(write_settings(tmp_path, tables))
    assert f"[agent] prices gpt-5.5 {setting.removeprefix('gpt-5.5 ')}" in caught.value.problems[0]


def test_prices_update_prints_changes_to_long_prices() -> None:
    def changes(old: dict[str, Rates], new: dict[str, Rates]) -> list[str]:
        return prices_update.diff(
            prices.Section("x", "2026-11-20", tuple(old.items())),
            prices.Section("x", "2026-11-21", tuple(new.items())),
        )

    no_long = {"gpt-5.5": Rates(5.0, 30.0)}
    # The threshold is printed in full, not as 1e+06.
    first = {"gpt-5.5": Rates(5.0, 30.0, above=1000001, long=Rates(10.0, 45.0, 1.0))}
    second = {"gpt-5.5": Rates(5.0, 30.0, above=999999999, long=Rates(12.0, 45.0, 1.0))}

    assert changes({}, first) == [
        "added gpt-5.5: input 5, output 30, above 1000001, "
        "long.input 10, long.output 45, long.cached_input 1"
    ]
    assert changes(no_long, first) == [
        "changed gpt-5.5: above added at 1000001; long.cached_input added at 1; "
        "long.input added at 10; long.output added at 45"
    ]
    assert changes(first, second) == [
        "changed gpt-5.5: above 1000001 to 999999999; long.input 10 to 12"
    ]
