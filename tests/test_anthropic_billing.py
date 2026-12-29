"""What a call to Anthropic costs beyond its plain tokens: fallback attempts, web searches and
code execution. Every call goes to a local fake of Anthropic."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

import config_cases
from model_gate import Gate, Provider, anthropic_client
from scrimmage import cli, config, plan, prices, prices_update, state
from scrimmage.errors import ConfigError, ScrimmageRefused
from scrimmage.prices import Rates
from scrimmage.providers.impl.wire import wrap_fields
from scrimmage.providers.registry import built_in

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
ANTHROPIC = built_in().get("anthropic")

# Dollars per million tokens. DEAR costs more than any model in the shipped price file.
CHEAP_FAST = Rates(6.0, 30.0)
CHEAP = Rates(1.0, 5.0, tiers=(("fast", CHEAP_FAST),))
DEAR_FAST = Rates(600.0, 3000.0)
DEAR = Rates(100.0, 500.0, tiers=(("fast", DEAR_FAST),))
PRICES = {"claude-cheap": CHEAP, "claude-dear": DEAR}
FAST_PRICES = {"claude-cheap": CHEAP_FAST, "claude-dear": DEAR_FAST}

CODE_EXECUTION = {"type": "code_execution_20250825", "name": "code_execution"}
PRICE_FILE = """
[anthropic]
url = "https://example.test/prices"
as_of = "2026-11-24"
[anthropic.fees]
web_search_request = 0.05
[anthropic.models."claude-cheap"]
input = 1
output = 5
"""


@pytest.fixture(autouse=True)
def remove_the_gate() -> Iterator[None]:
    yield
    state.install(None)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def call_claude(reply: bytes, body: dict[str, Any] | None = None, **settings: Any) -> Gate:
    """Make one call that gets this reply. The body adds to the request or replaces parts of it."""
    run = Gate(**{"hosts": (), "prices": tuple(PRICES.items()), **settings})
    provider = Provider(run.events, lambda request: httpx2.Response(200, content=reply))
    anthropic_client(provider).messages.create(
        model="claude-cheap",
        max_tokens=100,
        messages=[{"role": "user", "content": "hi"}],
        extra_body=body,
    )
    return run


def settled(run: Gate) -> float:
    [(_, dollars)] = run.sink.settles
    return dollars


def held(run: Gate) -> float:
    [dollars] = run.budget.reserved
    return dollars


def token_cost(rates: Rates, tokens_in: int, tokens_out: int) -> float:
    return (tokens_in * rates.input + tokens_out * rates.output) / 1e6


def hold_for(tokens_in: int, tokens_out: int, **request: Any) -> float:
    """The dollars held for a call to claude-cheap with this request."""
    fields = wrap_fields(request)
    rates = ANTHROPIC.price("claude-cheap", PRICES)
    assert rates is not None
    rates = rates.at(ANTHROPIC.request_tier(fields))
    return ANTHROPIC.most_cost(tokens_in, tokens_out, rates, path="/v1/messages", fields=fields)


# Fallbacks. When a model declines, Anthropic can run the request again on another model.


def fallback_reply(model: str, speed: str, kind: str = "fallback_message") -> bytes:
    """claude-cheap reads 5 tokens and declines, then this model reads 5 and writes 50."""
    attempts = [
        {"type": "message", "model": "claude-cheap", "input_tokens": 5, "output_tokens": 0},
        {"type": kind, "model": model, "input_tokens": 5, "output_tokens": 50},
    ]
    usage = {"input_tokens": 5, "output_tokens": 50, "speed": speed, "iterations": attempts}
    return json.dumps({"type": "message", "model": model, "usage": usage}).encode()


def test_every_attempt_of_a_fallback_is_settled_at_its_own_models_price() -> None:
    fable, opus = Rates(10.0, 50.0), Rates(5.0, 25.0)
    run = call_claude(
        fixture("doc_fallback.json"),
        {"model": "claude-fable-5"},
        prices=(("claude-fable-5", fable), ("claude-opus-4-8", opus)),
    )
    assert settled(run) == pytest.approx(token_cost(fable, 535, 0) + token_cost(opus, 412, 264))
    assert run.line["tokens"] == {"input": 535 + 412, "output": 264, "cached": 0}
    assert run.line["cost_estimated"] is False


def test_two_attempts_that_are_not_marked_as_a_fallback_are_both_settled() -> None:
    run = call_claude(fallback_reply("claude-dear", "standard", kind="message"))
    assert settled(run) == pytest.approx(token_cost(CHEAP, 5, 0) + token_cost(DEAR, 5, 50))


def test_a_fallback_to_a_model_with_no_price_is_settled_at_the_dearest_price() -> None:
    run = call_claude(
        fallback_reply("claude-unpriced", "standard"),
        {"fallbacks": [{"model": "claude-unpriced"}]},
    )
    assert settled(run) == pytest.approx(token_cost(CHEAP, 5, 0) + token_cost(DEAR, 5, 50))
    assert held(run) >= settled(run)


@pytest.mark.parametrize(
    "bad_attempt",
    [
        {"type": "message", "model": "claude-cheap", "input_tokens": -1, "output_tokens": 0},
        {"type": "message", "model": "claude-cheap"},
    ],
)
def test_the_cost_of_a_call_with_an_unreadable_attempt_is_marked_as_estimated(
    bad_attempt: dict[str, Any],
) -> None:
    reply = json.loads(fallback_reply("claude-dear", "standard"))
    reply["usage"]["iterations"][0] = bad_attempt
    run = call_claude(json.dumps(reply).encode(), {"fallbacks": [{"model": "claude-dear"}]})
    assert run.line["cost_estimated"] is True


FIRST_ATTEMPT = token_cost(CHEAP, 1000, 500)


@pytest.mark.parametrize(
    ("request_fields", "expected"),
    [
        ({}, FIRST_ATTEMPT),
        (
            {"fallbacks": [{"model": "claude-dear"}, {"model": "claude-cheap"}]},
            FIRST_ATTEMPT + token_cost(DEAR, 1000, 500) + token_cost(CHEAP, 1000, 500),
        ),
        (
            {"fallbacks": [{"model": "claude-dear", "max_tokens": 8000, "speed": "fast"}]},
            FIRST_ATTEMPT + token_cost(DEAR_FAST, 1000, 8000),
        ),
        # A lower max_tokens does not lower the hold.
        (
            {"fallbacks": [{"model": "claude-dear", "max_tokens": 10}]},
            FIRST_ATTEMPT + token_cost(DEAR, 1000, 500),
        ),
        (
            {"fallbacks": [{"model": "claude-dear", "max_tokens": "8000", "speed": 5}]},
            FIRST_ATTEMPT + token_cost(DEAR, 1000, 500),
        ),
        # The model is not known, so the hold takes the dearest price.
        (
            {"fallbacks": [{"model": "claude-unpriced"}]},
            FIRST_ATTEMPT + token_cost(DEAR, 1000, 500),
        ),
        ({"fallbacks": "default"}, FIRST_ATTEMPT + token_cost(DEAR, 1000, 500)),
    ],
)
def test_the_hold_covers_every_attempt_a_request_allows(
    request_fields: dict[str, Any], expected: float
) -> None:
    assert hold_for(1000, 500, **request_fields) == pytest.approx(expected)


def test_a_fallback_to_the_same_model_is_held_at_its_own_speed() -> None:
    """The fallback was once held at the fast price of the request."""
    fallback = {"model": "claude-cheap", "speed": None}
    expected = token_cost(CHEAP_FAST, 1000, 500) + token_cost(CHEAP, 1000, 500)
    assert hold_for(1000, 500, speed="fast", fallbacks=[fallback]) == pytest.approx(expected)


# A reply does not say how fast each attempt ran, so the speed is read from the request.


def test_a_fast_fallback_does_not_make_the_first_attempt_fast() -> None:
    """Both attempts were once settled at the fast price, which was above the hold."""
    run = call_claude(
        fallback_reply("claude-cheap", "fast"),
        {"fallbacks": [{"model": "claude-cheap", "speed": "fast"}]},
    )
    assert settled(run) == pytest.approx(token_cost(CHEAP, 5, 0) + token_cost(CHEAP_FAST, 5, 50))
    assert held(run) >= settled(run)


def test_a_standard_fallback_does_not_make_a_fast_first_attempt_cheaper() -> None:
    """Both attempts were once settled at the standard price, which was below the bill."""
    run = call_claude(
        fallback_reply("claude-dear", "standard"),
        {"speed": "fast", "fallbacks": [{"model": "claude-dear", "speed": None}]},
    )
    assert settled(run) == pytest.approx(token_cost(CHEAP_FAST, 5, 0) + token_cost(DEAR, 5, 50))
    assert held(run) >= settled(run)


@pytest.mark.parametrize("request_speed", [None, "fast"])
@pytest.mark.parametrize("fallback_speed", ["absent", None, "fast"])
@pytest.mark.parametrize("model", ["claude-cheap", "claude-dear"])
def test_every_mix_of_speeds_is_settled_at_the_bill_and_held_at_least_that(
    request_speed: str | None, fallback_speed: str | None, model: str
) -> None:
    fallback = {"model": model, "speed": fallback_speed}
    if fallback_speed == "absent":
        del fallback["speed"]
        fallback_speed = request_speed
    body: dict[str, Any] = {"fallbacks": [fallback]}
    if request_speed:
        body["speed"] = request_speed

    first = token_cost(CHEAP_FAST if request_speed else CHEAP, 5, 0)
    second = token_cost((FAST_PRICES if fallback_speed else PRICES)[model], 5, 50)
    for speed_in_reply in ("standard", "fast"):
        run = call_claude(fallback_reply(model, speed_in_reply), body)
        assert settled(run) == pytest.approx(first + second)
        assert held(run) >= settled(run)


def test_a_model_named_at_two_speeds_is_settled_at_the_dearer_one() -> None:
    standard = {"model": "claude-dear", "speed": None}
    fast = {"model": "claude-dear", "speed": "fast"}
    run = call_claude(fallback_reply("claude-dear", "standard"), {"fallbacks": [standard, fast]})
    assert settled(run) == pytest.approx(token_cost(CHEAP, 5, 0) + token_cost(DEAR_FAST, 5, 50))
    assert held(run) >= settled(run)


def test_a_model_the_request_did_not_name_is_settled_at_the_dearer_speed() -> None:
    run = call_claude(
        fallback_reply("claude-dear", "standard"),
        {"speed": "fast", "fallbacks": [{"model": "claude-cheap", "speed": None}]},
    )
    expected = token_cost(CHEAP_FAST, 5, 0) + token_cost(DEAR_FAST, 5, 50)
    assert settled(run) == pytest.approx(expected)


def test_an_attempt_that_is_not_a_fallback_is_settled_at_the_speed_in_the_reply() -> None:
    run = call_claude(fallback_reply("claude-cheap", "fast", kind="compaction"))
    assert settled(run) == pytest.approx(token_cost(CHEAP, 5, 0) + token_cost(CHEAP_FAST, 5, 50))


def test_without_a_readable_request_every_attempt_is_settled_at_the_speed_in_the_reply() -> None:
    used = ANTHROPIC.usage(fallback_reply("claude-cheap", "fast"))
    rates = ANTHROPIC.price("claude-cheap", PRICES)
    assert rates is not None
    expected = token_cost(CHEAP_FAST, 5, 0) + token_cost(CHEAP_FAST, 5, 50)
    assert ANTHROPIC.cost(rates.at(used.tier), used) == pytest.approx(expected)


# Web search. Anthropic charges $0.01 for each search on top of the tokens.


@pytest.mark.parametrize(
    ("server_tool_use", "fee"),
    [
        ({"web_search_requests": 1}, 0.01),
        ({"web_search_requests": 3}, 0.03),
        ({"web_fetch_requests": 4}, 0.0),
    ],
)
def test_each_web_search_in_a_reply_adds_its_fee(
    server_tool_use: dict[str, int], fee: float
) -> None:
    reply = json.loads(fixture("real_web_search.json"))
    reply["usage"]["server_tool_use"] = server_tool_use
    run = call_claude(json.dumps(reply).encode())
    assert settled(run) == pytest.approx(token_cost(CHEAP, 13646, 391) + fee)


def test_a_request_that_offers_web_search_is_held_for_its_searches() -> None:
    search = {"type": "web_search_20250305", "name": "web_search"}
    # Anthropic caches what a server tool returns, at 1.25 times the input price.
    tokens = token_cost(CHEAP, 1250, 0)
    assert hold_for(1000, 0, tools=[{**search, "max_uses": 5}]) == pytest.approx(tokens + 0.05)
    # With no usable max_uses, 10 searches are held.
    assert hold_for(1000, 0, tools=[search]) == pytest.approx(tokens + 0.10)
    assert hold_for(1000, 0, tools=[{**search, "max_uses": True}]) == pytest.approx(tokens + 0.10)


def test_a_request_that_offers_web_fetch_is_held_at_the_cache_write_price() -> None:
    fetch = {"type": "web_fetch_20250910", "name": "web_fetch"}
    assert hold_for(1000, 0, tools=[fetch]) == pytest.approx(token_cost(CHEAP, 1250, 0))


def search_fee(rates: Rates, team_file_fees: dict[str, float] | None = None) -> float:
    found = ANTHROPIC.price("claude-test", {"claude-test": rates}, team_file_fees)
    assert found is not None
    return dict(found.fees)["web_search_request"]


def test_the_most_specific_search_fee_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    no_fee = PRICE_FILE.replace("[anthropic.fees]\nweb_search_request = 0.05\n", "")
    monkeypatch.setattr(prices, "shipped", lambda: prices.parse(no_fee, "shipped"))
    assert search_fee(CHEAP) == 0.01

    monkeypatch.setattr(prices, "shipped", lambda: prices.parse(PRICE_FILE, "shipped"))
    assert search_fee(CHEAP) == 0.05

    team_file_fees = {"web_search_request": 0.06}
    assert search_fee(CHEAP, team_file_fees) == 0.06

    own_fee = Rates(1.0, 5.0, fees=(("web_search_request", 0.07),))
    assert search_fee(own_fee, team_file_fees) == 0.07

    # A team may choose to count its searches as free.
    free = Rates(1.0, 5.0, fees=(("web_search_request", 0.0),))
    assert search_fee(free, team_file_fees) == 0.0


@pytest.mark.parametrize(
    ("agent_prices", "fee"),
    [
        ("", 0.05),
        (
            '[agent.prices."claude-cheap"]\ninput = 1\noutput = 5\nweb_search_request = 0.07\n',
            0.07,
        ),
    ],
    ids=["price file", "agent prices"],
)
def test_a_team_price_files_search_fee_goes_from_the_file_to_the_bill(
    agent_prices: str, fee: float, tmp_path: Path
) -> None:
    """The fee in the team's price file was once lost on its way to the agent's process."""
    settings = tmp_path / "scrimmage.toml"
    settings.write_text(config_cases.AGENT + agent_prices + config_cases.TEST)
    (tmp_path / "scrimmage-runs").mkdir()
    (tmp_path / "scrimmage-runs" / "prices.toml").write_text(PRICE_FILE)
    loaded = config.load(settings)
    made = plan.plan_for(loaded, plan.rows(loaded)[0], "run-1")
    sent = plan.Plan.from_json(json.loads(json.dumps(made.to_json())))

    run = call_claude(
        fixture("real_web_search.json"),
        prices=sent.prices,
        file_prices=sent.file_prices,
        file_fees=sent.file_fees,
    )
    assert settled(run) == pytest.approx(token_cost(CHEAP, 13646, 391) + fee)


@pytest.mark.parametrize(
    ("fee", "message"),
    [
        ("web_search_request = -1", "expected dollars for each request"),
        ('web_search_request = "x"', "expected dollars for each request"),
        ("web_search_request = true", "expected dollars for each request"),
        ("web_search_request = nan", "expected dollars for each request"),
        ("web_search_request = 0.00001", "may not make it free"),
        ("web_crawl_request = 1", "unknown fee"),
    ],
)
def test_a_price_file_with_a_bad_fee_is_rejected(fee: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        prices.parse(PRICE_FILE.replace("web_search_request = 0.05", fee), "the file")


def test_a_price_file_may_set_a_models_search_fee_but_not_make_it_free() -> None:
    section = prices.parse(PRICE_FILE + "web_search_request = 0.02\n", "the file").sections[0][1]
    assert dict(section.models)["claude-cheap"].fees == (("web_search_request", 0.02),)
    with pytest.raises(ConfigError, match="may not make it free"):
        prices.parse(PRICE_FILE + "web_search_request = 0\n", "the file")


def test_prices_update_lists_a_changed_fee() -> None:
    old = prices.parse(PRICE_FILE, "old")
    new = prices.parse(PRICE_FILE.replace("0.05", "0.06"), "new")
    assert prices_update.diff_files(old, new) == [
        "anthropic: as of 2026-11-24, the new file is as of 2026-11-24",
        "  changed fee web_search_request: 0.05 to 0.06",
    ]


def test_check_warns_of_a_fee_the_provider_does_not_charge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = tmp_path / "scrimmage.toml"
    settings.write_text(config_cases.MINIMAL)
    (tmp_path / "scrimmage-runs").mkdir()
    openai_section = PRICE_FILE.replace("[anthropic", "[openai")
    (tmp_path / "scrimmage-runs" / "prices.toml").write_text(PRICE_FILE + openai_section)
    assert cli.main(["check", str(settings)]) == 0
    warnings = capsys.readouterr().err
    assert "sets the fee openai web_search_request, which that provider does not charge" in warnings
    assert "anthropic web_search_request" not in warnings


# Code execution is billed by time, which a reply does not report, so no budget can count it.


@pytest.mark.parametrize(
    ("other_tool", "is_refused"),
    [
        ("web_search_20250305", True),
        ("web_search_20260209", False),
        ("web_fetch_20260209", False),
        ("web_search_20260318", False),
    ],
)
def test_code_execution_is_allowed_only_with_a_web_tool_that_makes_it_free(
    other_tool: str, is_refused: bool
) -> None:
    tools = [CODE_EXECUTION, {"type": other_tool, "name": "web"}]
    offered = ANTHROPIC.offered("/v1/messages", wrap_fields({"tools": tools}))
    assert bool(offered.refused) is is_refused
    assert ("code_execution" in offered.hosted_reads) is not is_refused
    assert not offered.unknown


def test_code_execution_alone_stops_a_run_before_anything_is_sent() -> None:
    run = Gate(hosts=(), prices=tuple(PRICES.items()))
    provider = Provider(run.events)
    with pytest.raises(anthropic.APIConnectionError) as error:
        anthropic_client(provider).messages.create(
            model="claude-cheap",
            max_tokens=100,
            messages=[{"role": "user", "content": "hi"}],
            extra_body={"tools": [CODE_EXECUTION]},
        )
    assert isinstance(error.value.__cause__, ScrimmageRefused)
    assert str(error.value.__cause__).startswith(
        "the model request offers code_execution_20250825, which Scrimmage cannot budget: "
        "code execution is billed by container time"
    )
    assert run.line["reason"] == "unmetered_tool"
    assert provider.sent == []


# A model with no price.


def test_a_claude_model_with_no_price_is_refused_with_a_link_and_no_guessed_price() -> None:
    """A guess from OpenAI's prices would be 20 to 25 times too low."""
    with pytest.raises(anthropic.APIConnectionError) as error:
        call_claude(fixture("real_answer.json"), {"model": "claude-unpriced"})
    assert isinstance(error.value.__cause__, ScrimmageRefused)
    message = str(error.value.__cause__)
    assert "{input = ..., output = ...}" in message
    assert "https://platform.claude.com/docs/en/about-claude/pricing" in message


def test_openais_example_price_is_a_full_line_to_paste() -> None:
    assert built_in().get("openai").price_example == (
        "{input = 0.15, output = 0.60} (dollars per million tokens)"
    )
