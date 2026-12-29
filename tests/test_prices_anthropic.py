"""Tests of the Anthropic prices that Scrimmage ships."""

import dataclasses

import httpx2
import pytest

from model_gate import Gate, Provider, anthropic_client
from scrimmage import prices
from scrimmage.prices import Rates
from scrimmage.providers.registry import builtin_providers

# Anthropic's pricing page and fast mode page, read by hand on 25 November 2026, in dollars per
# million tokens.
# The columns are input, output, cache read, 5 minute cache write and 1 hour cache write.
# The next five are the same rates for a call with more than 100,000 input tokens.
ANTHROPIC_PAGE = """
claude-fable-5-2   standard    8    40  0.2    10    16
claude-fable-5-2   fast       16    80  0.4    20    32
claude-mythos-5-2  standard    8    40  0.2    10    16
claude-mythos-5-2  fast       16    80  0.4    20    32
claude-fable-5-1   standard   10    50 0.25  12.5    20
claude-mythos-5-1  standard   10    50 0.25  12.5    20
claude-fable-5     standard   10    50    1  12.5    20
claude-mythos-5    standard   10    50    1  12.5    20
claude-opus-5-5    standard    4    20  0.2     5     8
claude-opus-5-5    fast        8    40  0.4    10    16
claude-opus-5      standard    5    25  0.5  6.25    10
claude-opus-5      fast       10    50    1  12.5    20
claude-opus-4-8    standard    5    25  0.5  6.25    10
claude-opus-4-8    fast       10    50    1  12.5    20
claude-opus-4-7    standard    5    25  0.5  6.25    10
claude-opus-4-6    standard    5    25  0.5  6.25    10
claude-opus-4-5    standard    5    25  0.5  6.25    10
claude-sonnet-5-5  standard    2    10  0.1   2.5     4
claude-sonnet-5    standard    2    10  0.2   2.5     4
claude-sonnet-4-6  standard    3    15  0.3  3.75     6
claude-sonnet-4-5  standard    3    15  0.3  3.75     6
claude-haiku-5-5   standard  0.1   0.5 0.01 0.125   0.2  0.5   2.5 0.05 0.625     1
claude-haiku-4-5   standard    1     5  0.1  1.25     2
"""


def read_rates(numbers: list[str]) -> Rates:
    input_rate, output_rate, cache_read, write_5m, write_1h = map(float, numbers)
    return Rates(
        input_rate, output_rate, cache_read, cache_write_5m=write_5m, cache_write_1h=write_1h
    )


def read_page(text: str) -> dict[str, Rates]:
    page: dict[str, Rates] = {}
    for line in text.strip().splitlines():
        model, tier, *numbers = line.split()
        rates = read_rates(numbers[:5])
        if len(numbers) > 5:
            rates = dataclasses.replace(rates, above=100_000, long=read_rates(numbers[5:]))
        if tier == "standard":
            page[model] = rates
        else:
            page[model] = dataclasses.replace(page[model], tiers=((tier, rates),))
    return page


def test_the_shipped_file_holds_exactly_the_prices_on_anthropics_page() -> None:
    section = prices.shipped().section("anthropic")
    assert section is not None
    assert dict(section.models) == read_page(ANTHROPIC_PAGE)
    assert section.fees == (("web_search_request", 0.01),)
    assert section.as_of == "2026-11-25"
    assert section.url == "https://platform.claude.com/docs/en/about-claude/pricing"


def call_haiku(run: Gate, usage: dict[str, int], question: str = "hi") -> bytes:
    """Make one call through the anthropic library and return the request body it sent."""
    reply = {"type": "message", "role": "assistant", "content": [], "usage": usage}
    provider = Provider(run.events, lambda _: httpx2.Response(200, json=reply))
    anthropic_client(provider).messages.create(
        model="claude-haiku-5-5",
        max_tokens=1000,
        messages=[{"role": "user", "content": question}],
    )
    [request] = provider.sent
    return request


@pytest.mark.parametrize(
    ("cache_reads", "millionths"),
    [
        (99_990, 10 * 0.10 + 99_990 * 0.01 + 1000 * 0.50),
        (99_991, 10 * 0.50 + 99_991 * 0.05 + 1000 * 2.50),
    ],
    ids=["100000 tokens", "100001 tokens"],
)
def test_haiku_5_5_costs_the_long_rates_over_100000_tokens_counting_cache_reads(
    cache_reads: int, millionths: float
) -> None:
    run = Gate(hosts=(), prices=())  # with no prices from the team, the shipped ones are used
    call_haiku(
        run, {"input_tokens": 10, "cache_read_input_tokens": cache_reads, "output_tokens": 1000}
    )
    [(_, dollars)] = run.sink.settles
    assert dollars == pytest.approx(millionths / 1e6)


def test_the_budget_holds_a_long_haiku_5_5_request_at_the_long_rates() -> None:
    run = Gate(hosts=(), prices=())
    request = call_haiku(run, {"input_tokens": 1, "output_tokens": 1}, question="a" * 400_000)
    # Four bytes are taken as one token, and the reply may use all of max_tokens.
    held = (len(request) // 4 * 0.50 + 1000 * 2.50) / 1e6
    assert run.budget.reserved == [pytest.approx(held)]


def test_the_shipped_file_prices_every_provider_scrimmage_speaks() -> None:
    """A provider with no section in the shipped file refuses every call with the budget on,
    which is the default, so a release that ships one without its prices is caught here."""
    supported = {provider.name for provider in builtin_providers()}
    priced = {name for name, section in prices.shipped().sections if section.models}
    assert priced == supported
