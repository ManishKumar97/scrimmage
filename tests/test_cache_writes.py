"""Tests of what OpenAI prompt cache writes cost, in the budget, the record and the settings."""

import json
from pathlib import Path

import httpx2
import jsonschema
import pytest

import config_cases
import scrimmage
from scrimmage import config, plan, provider_openai
from scrimmage.errors import ConfigError
from scrimmage.prices import Rates
from test_http_gate import Budget, gated, install, make_plan

__all__ = ["gated"]  # pytest finds this fixture by its name

CHAT = "https://api.openai.com/v1/chat/completions"
RESPONSES = "https://api.openai.com/v1/responses"
MODEL = "gpt-5.6-luna"
# The model's real prices, in dollars per million tokens.
LUNA = Rates(input=0.20, output=1.20, cached_input=0.02, cache_write_30m=0.25, cache_write_12h=0.50)
# The worked example of OpenAI's prompt caching guide, with output added.
# Of its 12,000 input tokens, 1,000 are neither cached nor written.
GUIDE_RATES = Rates(
    input=1.0, output=2.0, cached_input=0.1, cache_write_30m=1.25, cache_write_12h=2.5
)
GUIDE_USAGE = {
    "input_tokens": 12000,
    "input_tokens_details": {
        "cached_tokens": 4000,
        "cache_write_tokens": 7000,
        "cache_write_tokens_details": {"ttl_30m_tokens": 3000, "ttl_12h_tokens": 4000},
    },
    "output_tokens": 10,
}


def call_model(
    url: str, body: bytes, rates: Rates, reply: httpx2.Response
) -> tuple[float, dict[str, object]]:
    """Make one call. Return the dollars held while it ran and its line in the record."""
    budget = Budget(limit=1.0)
    sink, _ = install(make_plan(budget=1.0, prices=((MODEL, rates),)), budget)
    held: list[float] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        held.append(budget.ledger.reserved)
        return reply

    httpx2.Client(transport=httpx2.MockTransport(answer)).post(url, content=body)
    return held[0], sink.lines[0]


def load_with_price(folder: Path, price: str) -> config.Config:
    settings = folder / "scrimmage.toml"
    settings.write_text(config_cases.agent(f"prices = {{acme = {price}}}\n"))
    return config.load(settings)


# What a call holds in the budget and costs


@pytest.mark.parametrize(
    ("rates", "dearest_input", "cost"),
    [
        # The guide says $0.01515 for the input.
        (GUIDE_RATES, 2.5, 0.01515 + 10 * 2.0 / 1e6),
        # With no write rates, a written token costs the input rate.
        (Rates(input=1.0, output=2.0, cached_input=0.1), 1.0, (8000 + 400 + 20) / 1e6),
    ],
    ids=["write rates", "no write rates"],
)
def test_openais_worked_example_is_held_and_billed(
    gated: None, rates: Rates, dearest_input: float, cost: float
) -> None:
    body = json.dumps({"model": MODEL, "input": "hi", "max_output_tokens": 10}).encode()
    reply = {"object": "response", "output": [], "usage": GUIDE_USAGE}
    held, line = call_model(RESPONSES, body, rates, httpx2.Response(200, json=reply))
    assert held == pytest.approx((len(body) // 4 * dearest_input + 10 * 2.0) / 1e6)
    assert line["cost_usd"] == pytest.approx(cost)
    assert line["cost_estimated"] is False
    assert line["tokens"] == {"input": 12000, "output": 10, "cached": 4000}


def test_a_chat_hold_takes_input_at_most_at_the_30_minute_write_rate(gated: None) -> None:
    """Chat Completions cannot write for 12 hours. At that rate this call would hold $0.0549."""
    messages = [{"role": "user", "content": "x" * 400_000}]  # about 100,000 tokens
    body = json.dumps({"model": MODEL, "messages": messages, "max_tokens": 4096}).encode()
    reply = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    held, _ = call_model(CHAT, body, LUNA, httpx2.Response(200, json=reply))
    assert held == pytest.approx((len(body) // 4 * 0.25 + 4096 * 1.20) / 1e6)
    assert round(held, 4) == 0.0299


def test_a_chat_stream_with_no_counts_is_estimated_at_the_dearest_input_rate(gated: None) -> None:
    chunk = {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}}]}
    stream = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
    headers = {"content-type": "text/event-stream"}
    messages = [{"role": "user", "content": "hi"}]
    body = json.dumps({"model": MODEL, "messages": messages, "stream": True}).encode()
    reply = httpx2.Response(200, content=stream, headers=headers)
    _, line = call_model(CHAT, body, LUNA, reply)
    assert line["cost_estimated"] is True
    estimate = (len(body) // 4 * 0.25 + len(stream) // 4 * 1.20) / 1e6
    assert line["cost_usd"] == pytest.approx(round(estimate, 8))


def test_a_timed_out_call_is_estimated_at_the_dearest_input_rate(gated: None) -> None:
    def time_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    body = json.dumps({"model": MODEL, "input": "hi"}).encode()
    sink, _ = install(make_plan(budget=1.0, prices=((MODEL, LUNA),)), Budget(limit=1.0))
    with pytest.raises(httpx2.ReadTimeout):
        httpx2.Client(transport=httpx2.MockTransport(time_out)).post(RESPONSES, content=body)
    line = sink.lines[0]
    assert line["cost_estimated"] is True
    assert line["cost_usd"] == pytest.approx(len(body) // 4 * 0.50 / 1e6)


# How the written tokens are read from a reply


@pytest.mark.parametrize(
    ("usage", "cached", "written_30m", "written_12h"),
    [
        (GUIDE_USAGE, 4000, 3000, 4000),
        # Chat Completions gives no split, because it only writes for 30 minutes.
        (
            {
                "prompt_tokens": 2048,
                "completion_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 1024, "cache_write_tokens": 1000},
            },
            1024,
            1000,
            0,
        ),
        # A gateway may fill in the names of both APIs and leave one empty.
        (
            {
                "input_tokens": 1000,
                "output_tokens": 10,
                "prompt_tokens_details": None,
                "input_tokens_details": {"cached_tokens": 50, "cache_write_tokens": 900},
            },
            50,
            900,
            0,
        ),
        # The details of a real gpt-5-nano reply that wrote nothing.
        (
            {
                "input_tokens": 14,
                "input_tokens_details": {
                    "cache_write_tokens": 0,
                    "cache_write_tokens_details": {"ttl_12h_tokens": 0, "ttl_30m_tokens": 0},
                    "cached_tokens": 0,
                },
                "output_tokens": 65,
            },
            0,
            0,
            0,
        ),
        ({"prompt_tokens": 100, "completion_tokens": 5}, 0, 0, 0),
    ],
    ids=["responses", "chat", "both names", "nothing written", "no write count"],
)
def test_the_written_tokens_are_read_from_a_plain_and_a_streamed_reply(
    usage: dict[str, object], cached: int, written_30m: int, written_12h: int
) -> None:
    plain = json.dumps({"usage": usage})
    event = json.dumps({"type": "response.completed", "response": {"usage": usage}})
    for reply in (plain, f"event: response.completed\ndata: {event}\n\n"):
        used = provider_openai.usage(reply.encode())
        assert used.known
        assert used.cached == cached
        assert (used.written_30m, used.written_12h) == (written_30m, written_12h)


@pytest.mark.parametrize(
    ("counts", "written_12h"),
    [
        # Only 8,000 tokens were not cached, so all of them count as written.
        ({"cache_write_tokens": 8001}, 8000),
        ({"cache_write_tokens": -1}, 8000),
        ({"cache_write_tokens": "7000"}, 8000),
        ({"cache_write_tokens": True}, 8000),
        ({"cache_write_tokens_details": {"ttl_12h_tokens": 900, "ttl_30m_tokens": 0}}, 8000),
        # The total is good and the 12 hour count is not.
        (
            {"cache_write_tokens": 7000, "cache_write_tokens_details": {"ttl_12h_tokens": 7001}},
            7000,
        ),
        (
            {"cache_write_tokens": 7000, "cache_write_tokens_details": {"ttl_12h_tokens": 1.5}},
            7000,
        ),
    ],
)
def test_a_bad_count_is_read_as_the_most_tokens_at_the_12_hour_rate(
    counts: dict[str, object], written_12h: int
) -> None:
    usage = {
        "input_tokens": 12000,
        "output_tokens": 10,
        "input_tokens_details": {"cached_tokens": 4000, **counts},
    }
    used = provider_openai.usage(json.dumps({"usage": usage}).encode())
    assert (used.written_30m, used.written_12h) == (0, written_12h)


# Cache write rates in the team's own prices


@pytest.mark.parametrize(
    ("price", "rates"),
    [
        (
            "{input = 0.2, output = 1, cache_write_30m = 0.25, cache_write_12h = 0.5}",
            Rates(0.2, 1.0, cache_write_30m=0.25, cache_write_12h=0.5),
        ),
        (
            "{input = 0.2, output = 1, cache_write_30m = 0.25}",
            Rates(0.2, 1.0, cache_write_30m=0.25),
        ),
    ],
    ids=["both rates", "one rate"],
)
def test_a_teams_cache_write_rates_reach_the_agents_process(
    tmp_path: Path, price: str, rates: Rates
) -> None:
    settings = load_with_price(tmp_path, price)
    assert settings.agent.prices == (("acme", rates),)

    sent = plan.plan_for(settings, plan.rows(settings)[0], "run-1").to_json()
    assert plan.Plan.from_json(sent).prices == (("acme", rates),)
    schema = Path(scrimmage.__file__).parent / "schemas" / "plan.v1.json"
    jsonschema.Draft202012Validator(json.loads(schema.read_text())).validate(sent)


def test_a_cache_write_rate_below_the_input_price_is_rejected(tmp_path: Path) -> None:
    message = r"\[agent\] prices acme cache_write_12h: 0.1 is below input, 0.2"
    with pytest.raises(ConfigError, match=message):
        load_with_price(tmp_path, "{input = 0.2, output = 1, cache_write_12h = 0.1}")
