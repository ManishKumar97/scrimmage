"""Tests of what a call to an Anthropic model costs, and what the budget holds before the call."""

import json
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from model_gate import Gate, Provider, anthropic_client
from scrimmage.prices import Rates

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
MODEL = "claude-test"
QUESTION: list[Any] = [{"role": "user", "content": "hi"}]
CACHE_5M = {"type": "ephemeral", "ttl": "5m"}
CACHE_1H = {"type": "ephemeral", "ttl": "1h"}

# Dollars per million tokens. No cache write costs Anthropic's usual multiple of the input price.
FAST = Rates(10.0, 60.0, 1.0, cache_write_5m=13.0, cache_write_1h=22.0)
RATES = Rates(4.0, 20.0, 0.5, cache_write_5m=6.0, cache_write_1h=9.0, tiers=(("fast", FAST),))
NO_CACHE_RATES = Rates(4.0, 20.0)


def saved_reply(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def reply_with_usage(**usage: object) -> bytes:
    return json.dumps({**json.loads(saved_reply("doc_cached.json")), "usage": usage}).encode()


def start_run(rates: Rates = RATES, model: str = MODEL) -> Gate:
    return Gate(hosts=(), prices=((model, rates),))


def call_model(run: Gate, reply: bytes, **request: Any) -> bytes:
    """Make one call through the anthropic library and return the request body it sent."""
    provider = Provider(run.events, lambda _: httpx2.Response(200, content=reply))
    messages = anthropic_client(provider).messages
    answer = messages.create(**{"model": MODEL, "max_tokens": 100, "messages": QUESTION, **request})
    if request.get("stream"):
        list(answer)  # read the stream to its end
    [body] = provider.sent
    return body


def settled_cost(run: Gate) -> float:
    [(_, dollars)] = run.sink.settles
    return dollars


@pytest.mark.parametrize(
    ("file", "millionths", "tokens"),
    [
        ("real_answer.json", 16 * 4 + 17 * 20, (16, 17, 0)),
        ("real_stream_answer.sse", 16 * 4 + 14 * 20, (16, 14, 0)),
        ("real_cached.json", 13 * 4 + 3605 * 6 + 4508 * 9 + 4 * 20, (8126, 4, 0)),
        ("real_cache_read.json", 13 * 4 + 8113 * 0.5 + 4 * 20, (8126, 4, 8113)),
        # The last event of this stream holds null for every count but the output.
        (
            "doc_stream_cached.sse",
            2048 * 4 + 1800 * 0.5 + 148 * 6 + 100 * 9 + 503 * 20,
            (4096, 503, 1800),
        ),
        # Fills the cache and answers nothing.
        ("doc_prewarm.json", 8 * 4 + 5120 * 6, (5128, 0, 0)),
        # Cut short by max_tokens.
        ("real_tool_use_cut.json", 518 * 4 + 20 * 20, (518, 20, 0)),
        # One web search costs a cent.
        ("real_web_search.json", 13646 * 4 + 391 * 20 + 10_000, (13646, 391, 0)),
    ],
)
def test_a_reply_costs_the_sum_of_each_kind_of_token_at_its_own_rate(
    file: str, millionths: float, tokens: tuple[int, int, int]
) -> None:
    run = start_run()
    call_model(run, saved_reply(file), stream=file.endswith(".sse"))
    assert settled_cost(run) == pytest.approx(millionths / 1e6)
    assert run.line["cost_usd"] == pytest.approx(millionths / 1e6, abs=1e-8)
    assert run.line["cost_estimated"] is False
    assert run.line["tokens"] == dict(zip(("input", "output", "cached"), tokens, strict=True))


@pytest.mark.parametrize(
    "split",
    [{}, {"cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 100}}],
    ids=["no split", "split does not add up"],
)
def test_cache_writes_of_unclear_length_cost_the_one_hour_rate(split: dict[str, Any]) -> None:
    run = start_run()
    usage = {"input_tokens": 50, "output_tokens": 7, "cache_creation_input_tokens": 248, **split}
    call_model(run, reply_with_usage(**usage))
    assert settled_cost(run) == pytest.approx((50 * 4 + 248 * 9 + 7 * 20) / 1e6)


@pytest.mark.parametrize(
    ("file", "millionths"),
    [
        # A 5 minute write costs 1.25 times the input price and a 1 hour write 2 times.
        ("real_cached.json", 13 * 4 + 3605 * 5 + 4508 * 8 + 4 * 20),
        # A cache read costs the full input price, so the cost is never too low.
        ("real_cache_read.json", 13 * 4 + 8113 * 4 + 4 * 20),
    ],
)
def test_the_cost_when_the_team_gives_no_cache_rates(file: str, millionths: float) -> None:
    run = start_run(NO_CACHE_RATES)
    call_model(run, saved_reply(file))
    assert settled_cost(run) == pytest.approx(millionths / 1e6)


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": -1, "output_tokens": 1},
        {"input_tokens": True, "output_tokens": 1},
        {"input_tokens": "5", "output_tokens": 1},
        {"input_tokens": 5, "output_tokens": 1.5},
        {"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": -3},
        {"input_tokens": 5},
        {"output_tokens": 5},
        {},
    ],
)
def test_a_reply_with_bad_token_counts_is_charged_an_estimate(usage: dict[str, object]) -> None:
    run = start_run()
    reply = reply_with_usage(**usage)
    request = call_model(run, reply)
    # Four bytes are taken as one token.
    assert settled_cost(run) == pytest.approx((len(request) // 4 * 4 + len(reply) // 4 * 20) / 1e6)
    assert run.line["cost_estimated"] is True


def test_a_stream_cut_before_its_final_count_is_charged_an_estimate() -> None:
    run = start_run()
    reply, _ = saved_reply("doc_stream_cached.sse").split(b"event: message_delta")
    request = call_model(run, reply, stream=True)
    assert settled_cost(run) == pytest.approx((len(request) // 4 * 4 + len(reply) // 4 * 20) / 1e6)
    assert run.line["cost_estimated"] is True


@pytest.mark.parametrize(
    ("request_speed", "reply_speed"), [({"speed": "fast"}, {}), ({}, {"speed": "fast"})]
)
def test_a_call_costs_the_fast_rates_when_the_request_or_the_reply_says_fast(
    request_speed: dict[str, str], reply_speed: dict[str, str]
) -> None:
    run = start_run()
    usage = json.loads(saved_reply("doc_cached.json"))["usage"]
    call_model(run, reply_with_usage(**usage, **reply_speed), **request_speed)
    millionths = 2048 * 10 + 1800 * 1 + 148 * 13 + 100 * 22 + 503 * 60
    assert settled_cost(run) == pytest.approx(millionths / 1e6)


@pytest.mark.parametrize("service_tier", ["auto", "standard_only"])
def test_a_service_tier_in_the_request_does_not_change_the_cost(service_tier: str) -> None:
    run = start_run()
    call_model(run, saved_reply("real_answer.json"), service_tier=service_tier)
    assert settled_cost(run) == pytest.approx((16 * 4 + 17 * 20) / 1e6)


def test_a_dated_model_name_costs_the_price_of_the_name_without_the_date() -> None:
    run = start_run(model="claude-haiku-4-5")
    call_model(run, saved_reply("real_answer.json"), model="claude-haiku-4-5-20251001")
    assert settled_cost(run) == pytest.approx((16 * 4 + 17 * 20) / 1e6)


def test_counting_tokens_is_free_and_holds_nothing() -> None:
    run = start_run()
    reply = saved_reply("real_count_tokens.json")
    provider = Provider(run.events, lambda _: httpx2.Response(200, content=reply))
    anthropic_client(provider).messages.count_tokens(model=MODEL, messages=QUESTION)
    assert run.budget.reserved == []
    assert run.line["call"] == "model:anthropic/input_tokens"
    assert run.line["cost_usd"] == 0
    assert run.line["tokens"]["input"] == 15


def test_a_model_with_no_price_is_never_called() -> None:
    run = start_run()
    provider = Provider(run.events)
    with pytest.raises(anthropic.APIConnectionError) as error:
        anthropic_client(provider).messages.create(
            model="claude-unpriced", max_tokens=5, messages=QUESTION
        )
    assert "add it under [agent.prices]" in str(error.value.__cause__)
    assert provider.sent == []
    assert run.line["reason"] == "no_price"


@pytest.mark.parametrize(
    ("rates", "request_fields", "input_rate", "output_rate"),
    [
        (RATES, {}, 4, 20),
        (RATES, {"speed": "fast"}, 10, 60),
        (RATES, {"cache_control": None}, 4, 20),
        (RATES, {"cache_control": CACHE_5M}, 6, 20),
        (RATES, {"cache_control": CACHE_1H}, 9, 20),
        (RATES, {"system": [{"type": "text", "text": "s", "cache_control": CACHE_1H}]}, 9, 20),
        (
            RATES,
            {"tools": [{"name": "t", "input_schema": {}, "cache_control": {"type": "ephemeral"}}]},
            6,
            20,
        ),
        (
            RATES,
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "x", "cache_control": CACHE_5M}],
                    }
                ]
            },
            6,
            20,
        ),
        (NO_CACHE_RATES, {"cache_control": CACHE_5M}, 5, 20),
        (NO_CACHE_RATES, {"cache_control": CACHE_1H}, 8, 20),
        (Rates(4.0, 20.0, cache_write_5m=1.0), {"cache_control": CACHE_5M}, 4, 20),
    ],
    ids=[
        "no cache",
        "fast",
        "null cache_control",
        "5 minutes",
        "1 hour",
        "1 hour in system",
        "in a tool with no ttl",
        "in a message",
        "5 minutes with no rate",
        "1 hour with no rate",
        "write rate below input",
    ],
)
def test_the_budget_holds_the_most_a_call_could_cost(
    rates: Rates, request_fields: dict[str, Any], input_rate: float, output_rate: float
) -> None:
    run = start_run(rates)
    run.run.listed.add("t")  # a tool Scrimmage does not know would stop the call
    request = call_model(run, saved_reply("real_answer.json"), **request_fields)
    # Four bytes are taken as one token, and the reply may use all of max_tokens.
    held = (len(request) // 4 * input_rate + 100 * output_rate) / 1e6
    assert run.budget.reserved == [pytest.approx(held)]
