"""Tests of model prices: the shipped file, a team's own prices, and which price a model gets."""

import dataclasses
from pathlib import Path

import pytest

import config_cases
from scrimmage import cli, config, plan, prices, provider_openai
from scrimmage.errors import ConfigError
from scrimmage.prices import Rates
from scrimmage.providers.registry import built_in

# OpenAI's pricing page, read by hand on 1 December 2026, in dollars per million tokens.
# The columns are input, output, cached input, 30 minute cache write and 12 hour cache write.
# The next five are the same rates for a call with more than 272,000 input tokens.
# A "-" means the page lists no rate.
# The gpt-6.2 ultrafast rows are the list prices, not the lower price OpenAI bills for now.
OPENAI_PAGE = """
gpt-4o                 standard    2.5    10   1.25      -     -
gpt-4o                 fast       4.25    17  2.125      -     -
gpt-4o-2024-05-13      standard      5    15      -      -     -
gpt-4o-mini            standard   0.15   0.6  0.075      -     -
gpt-4o-mini            fast       0.25     1  0.125      -     -
gpt-4.1                standard      2     8    0.5      -     -
gpt-4.1                fast        3.5    14  0.875      -     -
gpt-4.1-mini           standard    0.4   1.6    0.1      -     -
gpt-4.1-mini           fast        0.7   2.8  0.175      -     -
gpt-4.1-nano           standard    0.1   0.4  0.025      -     -
gpt-5                  standard   1.25    10  0.125      -     -
gpt-5                  flex      0.625     5 0.0625      -     -
gpt-5                  fast        2.5    20   0.25      -     -
gpt-5-mini             standard   0.25     2  0.025      -     -
gpt-5-mini             flex      0.125     1 0.0125      -     -
gpt-5-mini             fast       0.45   3.6  0.045      -     -
gpt-5-nano             standard   0.05   0.4  0.005      -     -
gpt-5-nano             flex      0.025   0.2 0.0025      -     -
gpt-5-pro              standard     15   120      -      -     -
gpt-5.1                standard   1.25    10  0.125      -     -
gpt-5.1                flex      0.625     5 0.0625      -     -
gpt-5.1                fast        2.5    20   0.25      -     -
gpt-5.2                standard   1.75    14  0.175      -     -
gpt-5.2                flex      0.875     7 0.0875      -     -
gpt-5.2                fast        3.5    28   0.35      -     -
gpt-5.2-pro            standard     21   168      -      -     -
gpt-5.3-codex          standard   1.75    14  0.175      -     -
gpt-5.3-codex          fast        3.5    28   0.35      -     -
gpt-5.4-mini           standard   0.75   4.5  0.075      -     -
gpt-5.4-mini           flex      0.375  2.25 0.0375      -     -
gpt-5.4-mini           fast        1.5     9   0.15      -     -
gpt-5.4-nano           standard    0.2  1.25   0.02      -     -
gpt-5.4-nano           flex        0.1 0.625   0.01      -     -
gpt-6.2-astra          standard      8    40    0.4     10    20  16    60  0.8    20   40
gpt-6.2-astra          fast         16    80    0.8     20    40  32   120  1.6    40   80
gpt-6.2-astra          ultrafast    48   240    2.4     60   120  96   360  4.8   120  240
gpt-6.2-sol            standard      2    10    0.1    2.5     5   4    15  0.2     5   10
gpt-6.2-sol            fast          4    20    0.2      5    10   8    30  0.4    10   20
gpt-6.2-sol            ultrafast    12    60    0.6     15    30  24    90  1.2    30   60
gpt-6-astra            standard     10    50      1   12.5    25  20    75    2    25   50
gpt-6-astra            flex          5    25    0.5   6.25  12.5  10  37.5    1  12.5   25
gpt-6-astra            fast         20   100      2     25    50  40   150    4    50  100
gpt-6-astra            ultrafast    60   300      6     75   150 120   450   12   150  300
gpt-6.1-sol            standard      2    10    0.1    2.5     5   4    15  0.2     5   10
gpt-6.1-sol            flex          1     5   0.05   1.25   2.5   2   7.5  0.1   2.5    5
gpt-6.1-sol            fast          4    20    0.2      5    10   8    30  0.4    10   20
gpt-6.1-sol            ultrafast    12    60    0.6     15    30  24    90  1.2    30   60
gpt-6.1-terra          standard      1     5   0.05   1.25   2.5   2   7.5  0.1   2.5    5
gpt-6.1-terra          flex        0.5   2.5  0.025  0.625  1.25   1  3.75 0.05  1.25  2.5
gpt-6.1-terra          fast          2    10    0.1    2.5     5   4    15  0.2     5   10
gpt-6-luna             standard    0.1   0.5   0.01  0.125  0.25 0.2  0.75 0.02  0.25  0.5
gpt-6-luna             flex       0.05  0.25  0.005 0.0625 0.125 0.1 0.375 0.01 0.125 0.25
gpt-6-luna             fast        0.2     1   0.02   0.25   0.5 0.4   1.5 0.04   0.5    1
gpt-6-sol              standard      2    10    0.2    2.5     5   4    15  0.4     5   10
gpt-6-sol              flex          1     5    0.1   1.25   2.5   2   7.5  0.2   2.5    5
gpt-6-sol              fast          4    20    0.4      5    10   8    30  0.8    10   20
gpt-5.6-terra          standard      2    12    0.2    2.5     5   4    18  0.4     5   10
gpt-5.6-terra          flex          1     6    0.1   1.25   2.5   2     9  0.2   2.5    5
gpt-5.6-terra          fast          4    24    0.4      5    10   8    36  0.8    10   20
gpt-5.6-luna           standard    0.2   1.2   0.02   0.25   0.5 0.4   1.8 0.04   0.5    1
gpt-5.6-luna           flex        0.1   0.6   0.01  0.125  0.25 0.2   0.9 0.02  0.25  0.5
gpt-5.6-luna           fast        0.4   2.4   0.04    0.5     1 0.8   3.6 0.08     1    2
gpt-5.5                standard      5    30    0.5      -     -  10    45    1     -    -
gpt-5.5                flex        2.5    15   0.25      -     -   5  22.5  0.5     -    -
gpt-5.5                fast       12.5    75   1.25      -     -
gpt-5.5-pro            standard     30   180      -      -     -  60   270    -     -    -
gpt-5.4                standard    2.5    15   0.25      -     -   5  22.5  0.5     -    -
gpt-5.4                flex       1.25   7.5   0.13      -     - 2.5 11.25 0.25     -    -
gpt-5.4                fast          5    30    0.5      -     -
gpt-5.4-pro            standard     30   180      -      -     -  60   270    -     -    -
gpt-5.4-pro            flex         15    90      -      -     -  30   135    -     -    -
o3-pro                 standard     20    80      -      -     -
o3                     standard      2     8    0.5      -     -
o3                     flex          1     4   0.25      -     -
o3                     fast        3.5    14  0.875      -     -
chat-latest            standard      5    30    0.5      -     -
gpt-5-search-api       standard   1.25    10  0.125      -     -
text-embedding-3-small standard   0.02     0      -      -     -
text-embedding-3-large standard   0.13     0      -      -     -
text-embedding-ada-002 standard    0.1     0      -      -     -
"""


def read_rates(numbers: list[str]) -> Rates:
    cached, write_30m, write_12h = (None if n == "-" else float(n) for n in numbers[2:])
    return Rates(float(numbers[0]), float(numbers[1]), cached, write_30m, write_12h)


def read_page(text: str) -> dict[str, Rates]:
    page: dict[str, Rates] = {}
    for line in text.strip().splitlines():
        model, tier, *numbers = line.split()
        rates = read_rates(numbers[:5])
        if len(numbers) > 5:
            rates = dataclasses.replace(rates, above=272_000, long=read_rates(numbers[5:]))
        if tier == "standard":
            page[model] = rates
        else:
            tiers = (*page[model].tiers, (tier, rates))
            page[model] = dataclasses.replace(page[model], tiers=tiers)
    return page


SECTION = '[openai]\nurl = "https://example.test/prices"\nas_of = "2026-11-20"\n'
GPT_41 = '[openai.models."gpt-4.1"]\n'
DATED_41 = "gpt-4.1-2025-04-14"


def write_project(folder: Path, agent_prices: str = "", team_file: str = "") -> Path:
    """Write scrimmage.toml, and the team's price file if there is one."""
    settings = folder / "scrimmage.toml"
    settings.write_text(config_cases.AGENT + agent_prices + config_cases.TEST)
    if team_file:
        (folder / "scrimmage-runs").mkdir()
        (folder / "scrimmage-runs" / "prices.toml").write_text(team_file)
    return settings


def team_prices(settings: Path) -> dict[str, Rates]:
    """The team's own OpenAI prices, as a run of this project gets them."""
    loaded = config.load(settings)
    return dict(plan.plan_for(loaded, plan.rows(loaded)[0], "run-1").prices_for("openai"))


def input_price(model: str, team: dict[str, Rates]) -> float | None:
    rates = provider_openai.price(model, team)
    return None if rates is None else rates.input


def test_the_shipped_file_holds_the_rows_read_from_the_page() -> None:
    section = prices.shipped().section("openai")
    assert section is not None
    assert dict(section.models) == read_page(OPENAI_PAGE)
    assert section.as_of == "2026-12-01"
    assert section.url == "https://developers.openai.com/api/docs/pricing"


def test_the_code_no_longer_holds_a_price_table() -> None:
    assert not hasattr(provider_openai, "PRICES")


def test_a_call_over_the_threshold_gets_the_long_rates() -> None:
    rates = provider_openai.price("gpt-5.5", {})
    assert rates is not None
    assert (rates.sized(272_000).input, rates.sized(272_000).output) == (5.0, 30.0)
    assert (rates.sized(272_001).input, rates.sized(272_001).output) == (10.0, 45.0)


def test_agent_prices_then_the_team_file_then_the_shipped_file(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."gpt-4.1"]\ninput = 9.0\noutput = 9.0\n'
    team_file = (
        SECTION
        + (GPT_41 + "input = 7.0\noutput = 7.0\n")
        + '[openai.models."gpt-4o"]\ninput = 6.0\noutput = 6.0\n'
    )
    team = team_prices(write_project(tmp_path, agent_prices, team_file))
    assert input_price("gpt-4.1", team) == 9.0
    assert input_price("gpt-4o", team) == 6.0
    assert input_price("gpt-5", team) == 1.25
    # A dated name takes the price of the model it belongs to.
    assert input_price(DATED_41, team) == 9.0
    assert input_price("gpt-4o-2024-08-06", team) == 6.0
    assert input_price("gpt-5-2025-08-07", team) == 1.25


def test_without_a_team_file_the_shipped_file_prices_the_rest(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."gpt-4.1"]\ninput = 9.0\noutput = 9.0\n'
    team = team_prices(write_project(tmp_path, agent_prices))
    assert input_price("gpt-4.1", team) == 9.0
    assert input_price("gpt-4o", team) == 2.5


@pytest.mark.parametrize("model", ["gpt-9", "gpt-4o-audio-preview", "gpt-4.1-2025"])
def test_a_model_with_no_price_does_not_get_a_similar_models_price(model: str) -> None:
    assert provider_openai.price(model, {"gpt-4.1": Rates(9.0, 9.0)}) is None


def test_a_teams_price_for_a_model_beats_a_shipped_price_for_its_dated_name() -> None:
    dated = "gpt-4o-2024-05-13"
    assert input_price(dated, {}) == 5.0
    assert input_price(dated, {"gpt-4o": Rates(50.0, 50.0)}) == 50.0
    # Within the team's own prices, the exact name comes first.
    assert input_price(dated, {"gpt-4o": Rates(50.0, 50.0), dated: Rates(40.0, 40.0)}) == 40.0


def test_a_fetched_dated_row_cannot_undercut_the_teams_own_family_row(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."gpt-4.1"]\ninput = 50.0\noutput = 50.0\n'
    team_file = SECTION + f'[openai.models."{DATED_41}"]\ninput = 0.01\noutput = 0.01\n'
    team = team_prices(write_project(tmp_path, agent_prices, team_file))
    assert input_price(DATED_41, team) == 50.0
    assert input_price("gpt-4.1", team) == 50.0


def test_the_lookup_and_the_plans_dedupe_read_one_snapshot_rule_from_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    openai = built_in().get("openai")
    team = Rates(1.0, 2.0)
    assert openai.snapshot_family(DATED_41) == "gpt-4.1"
    assert openai.price(DATED_41, {"gpt-4.1": team}) == team

    # plan.py reads provider.snapshot_family, so a changed rule must change the lookup too.
    monkeypatch.setattr(provider_openai, "snapshot_family", lambda model: "family-of-all")
    assert openai.snapshot_family(DATED_41) == "family-of-all"
    assert openai.price(DATED_41, {"family-of-all": team}) == team
    assert openai.price(DATED_41, {"gpt-4.1": team}) is None


@pytest.mark.parametrize(("listed", "other"), [("fast", "priority"), ("priority", "fast")])
def test_fast_and_priority_are_one_tier_for_openai_and_two_for_anthropic(
    listed: str, other: str
) -> None:
    """OpenAI renamed its priority tier to fast. Anthropic sells them as two different things."""
    tier_rates = Rates(10.0, 50.0)
    row = Rates(5.0, 25.0, tiers=((listed, tier_rates),))

    openai = built_in().get("openai").price("m", {"m": row})
    assert openai is not None
    assert openai == row
    assert openai.at(listed) == openai.at(other) == tier_rates
    assert not openai.unpriced(other)

    anthropic = built_in().get("anthropic").price("m", {"m": row})
    assert anthropic is not None
    assert anthropic == row
    assert anthropic.at(listed) == tier_rates
    assert anthropic.at(other) == row
    assert anthropic.unpriced(other)


def test_a_tier_gets_its_own_rates_first_and_an_unlisted_tier_the_standard_rates() -> None:
    fast, priority = Rates(4.0, 8.0), Rates(5.0, 9.0)
    row = Rates(1.0, 2.0, tiers=(("fast", fast), ("priority", priority)))
    rates = provider_openai.price("m", {"m": row})
    assert rates is not None
    assert rates.at("fast") == fast
    assert rates.at("priority") == priority
    assert rates.at("flex") == row
    assert rates.at(None) == row


def test_a_team_row_with_only_tiers_fast_prices_a_reply_naming_priority(tmp_path: Path) -> None:
    agent_prices = (
        '\n[agent.prices."gpt-4.1"]\ninput = 2.0\noutput = 8.0\n'
        '\n[agent.prices."gpt-4.1".tiers.fast]\ninput = 3.5\noutput = 14.0\n'
    )
    rates = provider_openai.price("gpt-4.1", team_prices(write_project(tmp_path, agent_prices)))
    assert rates is not None
    assert rates.at("fast") == rates.at("priority") == Rates(3.5, 14.0)


def test_check_names_each_prices_source_and_age(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_prices = '\n[agent.prices."gpt-4.1"]\ninput = 9.0\noutput = 9.0\n'
    team_file = SECTION + GPT_41 + "input = 7.0\noutput = 7.0\n"
    settings = write_project(tmp_path, agent_prices, team_file)
    assert cli.main(["check", str(settings)]) == 0
    assert (
        "  prices   OpenAI 2026-11-20, Anthropic 2026-11-25\n"
        "\n"
        "price gpt-4.1: [agent.prices]\n"
        "prices: scrimmage-runs/prices.toml, OpenAI prices as of 2026-11-20 (1 model)\n"
        "prices: the shipped prices.toml, OpenAI prices as of 2026-12-01 (36 models)\n"
        "prices: the shipped prices.toml, Anthropic prices as of 2026-11-25 (18 models)\n"
    ) in capsys.readouterr().out


def test_check_lists_no_price_sources_when_the_team_has_no_prices(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["check", str(write_project(tmp_path))]) == 0
    assert "prices.toml" not in capsys.readouterr().out


def test_agent_prices_may_still_price_a_model_at_zero(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."mine"]\ninput = 0\noutput = 0\n'
    assert team_prices(write_project(tmp_path, agent_prices))["mine"] == Rates(0.0, 0.0)


@pytest.mark.parametrize(
    ("value", "message"), [('"seven"', "expected dollars per million tokens"), ("0", "0 is below")]
)
def test_a_bad_team_file_stops_the_load_and_names_the_line(
    value: str, message: str, tmp_path: Path
) -> None:
    team_file = SECTION + GPT_41 + f"input = {value}\noutput = 8\n"
    settings = write_project(tmp_path, team_file=team_file)
    with pytest.raises(ConfigError) as caught:
        config.load(settings)
    problem = caught.value.problems[0]
    assert f"scrimmage-runs/prices.toml openai models gpt-4.1 input: {message}" in problem
    assert "(line 4)" in problem


STANDARD = GPT_41 + "input = 2\noutput = 8\n"
TIER = STANDARD + '[openai.models."gpt-4.1".tiers.'
EMBEDDING = '[openai.models."text-embedding-9"]\n'


@pytest.mark.parametrize(
    ("models", "message"),
    [
        (GPT_41 + "input = 0\noutput = 8\n", "input: 0 is below 0.001"),
        (GPT_41 + "input = 0.0009\noutput = 8\n", "input: 0.0009 is below 0.001"),
        (GPT_41 + "input = inf\noutput = 8\n", "input: expected dollars"),
        (GPT_41 + "input = 2\noutput = 0\n", "output: 0 is below 0.001"),
        (GPT_41 + "input = 2\noutput = nan\n", "output: expected dollars"),
        (STANDARD + "cached_input = 0\n", "cached_input: 0 is below 0.001"),
        (
            EMBEDDING + "input = 0.02\noutput = 0\ncached_input = 0\n",
            "cached_input: 0 is below 0.001",
        ),
        (TIER + "flex]\ninput = 0\noutput = 4\n", "tiers flex input: 0 is below 0.001"),
        (TIER + "flex]\ninput = 1\noutput = 0\n", "tiers flex output: 0 is below 0.001"),
        (
            TIER + "flex]\ninput = 1\noutput = 4\ncached_input = 0\n",
            "tiers flex cached_input: 0 is below 0.001",
        ),
        (TIER + "default]\ninput = 1\noutput = 4\n", "default is not a tier a file may price"),
        (TIER + "AUTO]\ninput = 1\noutput = 4\n", "AUTO is not a tier a file may price"),
    ],
)
def test_a_price_file_may_not_make_a_model_free(models: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        prices.parse(SECTION + models, "the file")


def test_a_price_file_may_hold_the_lowest_price_and_an_embedding_model_with_free_output() -> None:
    lowest = GPT_41 + "input = 0.001\noutput = 0.001\ncached_input = 0.001\n"
    file = prices.parse(SECTION + lowest + EMBEDDING + "input = 0.001\noutput = 0\n", "the file")
    assert dict(file.models("openai")) == {
        "gpt-4.1": Rates(0.001, 0.001, 0.001),
        "text-embedding-9": Rates(0.001, 0.0),
    }


@pytest.mark.parametrize(
    ("text", "message", "page"),
    [
        ("top = 1\n", "top: expected a provider's section", "prices"),
        (SECTION + "colour = 1\n", "openai colour: unknown setting", "prices"),
        (SECTION + STANDARD + "colour = 1\n", "gpt-4.1 colour: unknown setting", "configuration"),
    ],
)
def test_a_mistake_in_a_price_file_links_to_the_page_that_explains_it(
    text: str, message: str, page: str
) -> None:
    with pytest.raises(ConfigError, match=message) as caught:
        prices.parse(text, "the file")
    assert f"https://manishkumar97.github.io/scrimmage/{page}/" in caught.value.problems[0]
