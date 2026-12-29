"""Tests of price files with a section for each provider, and of what Anthropic's rows need."""

from pathlib import Path

import pytest

import config_cases
from scrimmage import cli, config, plan, prices, prices_update
from scrimmage.errors import ConfigError
from scrimmage.prices import Rates
from scrimmage.providers.registry import built_in

OPENAI = '[openai]\nurl = "https://example.test/openai"\nas_of = "2026-11-20"\n'
ANTHROPIC = '[anthropic]\nurl = "https://example.test/anthropic"\nas_of = "2026-11-25"\n'
OPENAI_SECTION = (
    OPENAI
    + '[openai.models."shared"]\ninput = 2\noutput = 8\n'
    + '[openai.models."only-openai"]\ninput = 1\noutput = 4\n'
)
ANTHROPIC_SECTION = (
    ANTHROPIC
    + '[anthropic.models."shared"]\ninput = 3\noutput = 15\ncache_write_5m = 3.75\n'
    + '[anthropic.models."claude-haiku-4-5"]\ninput = 1\noutput = 5\n'
)
DATED_HAIKU = "claude-haiku-4-5-20251001"


def write_project(folder: Path, agent_prices: str = "", team_file: str = "") -> Path:
    """Write scrimmage.toml, and the team's price file if there is one."""
    settings = folder / "scrimmage.toml"
    settings.write_text(config_cases.AGENT + agent_prices + config_cases.TEST)
    (folder / "scrimmage-runs").mkdir()
    if team_file:
        (folder / "scrimmage-runs" / "prices.toml").write_text(team_file)
    return settings


def team_prices(settings: Path, provider: str) -> dict[str, Rates]:
    """The team's own prices for one provider, as the agent's process gets them."""
    loaded = config.load(settings)
    sent = plan.plan_for(loaded, plan.rows(loaded)[0], "run-1").to_json()
    return dict(plan.Plan.from_json(sent).prices_for(provider))


def input_price(provider: str, model: str, team: dict[str, Rates]) -> float | None:
    rates = built_in().get(provider).price(model, team)
    return None if rates is None else rates.input


def test_a_model_is_priced_only_from_its_own_providers_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both = prices.parse(OPENAI_SECTION + ANTHROPIC_SECTION, "the file")
    monkeypatch.setattr(prices, "shipped", lambda: both)
    assert input_price("openai", "shared", {}) == 2
    assert input_price("anthropic", "shared", {}) == 3
    assert input_price("anthropic", DATED_HAIKU, {}) == 1
    assert input_price("anthropic", "only-openai", {}) is None
    assert input_price("openai", "claude-haiku-4-5", {}) is None

    # A provider with no section has no prices.
    only_openai = prices.parse(OPENAI_SECTION, "the file")
    monkeypatch.setattr(prices, "shipped", lambda: only_openai)
    assert input_price("anthropic", "shared", {}) is None


def test_a_team_files_section_prices_only_its_own_provider(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."gpt-5"]\ninput = 9\noutput = 9\n'
    team_file = (
        OPENAI
        + '[openai.models."gpt-4.1"]\ninput = 7\noutput = 7\n'
        + ANTHROPIC
        + '[anthropic.models."gpt-4o"]\ninput = 6\noutput = 6\n'
    )
    settings = write_project(tmp_path, agent_prices, team_file)
    openai = team_prices(settings, "openai")
    assert openai == {"gpt-5": Rates(9, 9), "gpt-4.1": Rates(7, 7)}
    assert team_prices(settings, "anthropic") == {"gpt-5": Rates(9, 9), "gpt-4o": Rates(6, 6)}
    # OpenAI's gpt-4o keeps its shipped price.
    assert input_price("openai", "gpt-4o", openai) == 2.5


def test_a_fetched_dated_claude_row_cannot_undercut_the_teams_own_price(tmp_path: Path) -> None:
    agent_prices = '\n[agent.prices."claude-haiku-4-5"]\ninput = 9\noutput = 9\n'
    team_file = ANTHROPIC + f'[anthropic.models."{DATED_HAIKU}"]\ninput = 0.5\noutput = 0.5\n'
    team = team_prices(write_project(tmp_path, agent_prices, team_file), "anthropic")
    assert input_price("anthropic", DATED_HAIKU, team) == 9


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("anthropic", "acme-20250230"),  # 30 February
        ("anthropic", "acme-2025100"),
        ("anthropic", "acme-202510011"),
        # Each provider writes its dates in its own way.
        ("anthropic", "acme-2025-01-01"),
        ("openai", "acme-20250101"),
    ],
)
def test_a_name_that_does_not_end_in_the_providers_date_gets_no_price(
    provider: str, model: str
) -> None:
    assert input_price(provider, model, {"acme": Rates(1, 2)}) is None
    assert built_in().get(provider).snapshot_family(model) == model


CLAUDE_ROW = ANTHROPIC + '[anthropic.models."claude"]\n'


def test_a_price_file_may_set_cache_write_rates_for_a_model_a_tier_and_long_calls() -> None:
    text = (
        CLAUDE_ROW
        + "input = 1\noutput = 5\ncache_write_5m = 1.25\ncache_write_1h = 2\n"
        + '[anthropic.models."claude".tiers.fast]\ninput = 2\noutput = 10\ncache_write_1h = 4\n'
        + '[anthropic.models."claude".long]\nabove = 100000\ninput = 2\noutput = 8\n'
        + "cache_write_5m = 2.5\ncache_write_1h = 4\n"
    )
    rates = dict(prices.parse(text, "the file").models("anthropic"))["claude"]
    assert rates == Rates(
        1,
        5,
        cache_write_5m=1.25,
        cache_write_1h=2,
        tiers=(("fast", Rates(2, 10, cache_write_1h=4)),),
        above=100_000,
        long=Rates(2, 8, cache_write_5m=2.5, cache_write_1h=4),
    )
    assert rates.at("fast").cache_write_1h == 4
    assert rates.sized(100_000).cache_write_1h == 2
    assert rates.sized(100_001).cache_write_1h == 4


def test_a_team_may_set_cache_write_rates_in_agent_prices(tmp_path: Path) -> None:
    agent_prices = (
        '\n[agent.prices."claude"]\ninput = 1\noutput = 5\n'
        "cache_write_5m = 1.25\ncache_write_1h = 2\n"
    )
    team = team_prices(write_project(tmp_path, agent_prices), "anthropic")
    assert team == {"claude": Rates(1, 5, cache_write_5m=1.25, cache_write_1h=2)}


def test_a_cache_write_may_cost_the_same_as_input_at_the_lowest_price() -> None:
    text = CLAUDE_ROW + "input = 0.001\noutput = 0.001\ncache_write_5m = 0.001\n"
    rates = Rates(0.001, 0.001, cache_write_5m=0.001)
    assert prices.parse(text, "the file").models("anthropic") == (("claude", rates),)


WRITE_COSTS_2 = "input = 1\noutput = 5\ncache_write_1h = 2\n"
LONG = '[anthropic.models."claude".long]\nabove = 9\n'


@pytest.mark.parametrize(
    ("rates", "message"),
    [
        ("input = 2\noutput = 5\ncache_write_5m = 1.9\n", "cache_write_5m: 1.9 is below input, 2"),
        ("input = 2\noutput = 5\ncache_write_1h = 1\n", "cache_write_1h: 1 is below input, 2"),
        ('input = 1\noutput = 5\ncache_write_5m = "a lot"\n', "cache_write_5m: expected dollars"),
        (
            WRITE_COSTS_2 + LONG + "input = 1\noutput = 5\ncache_write_1h = 1.5\n",
            "long cache_write_1h: 1.5 is below the 2 of a short call",
        ),
        # A 1 hour write rate that is left out is twice the input rate.
        (
            "input = 1\noutput = 5\n" + LONG + "input = 1\noutput = 5\ncache_write_1h = 1.5\n",
            "long cache_write_1h: 1.5 is below the 2 of a short call",
        ),
    ],
)
def test_a_price_file_with_a_bad_cache_write_rate_is_rejected(rates: str, message: str) -> None:
    with pytest.raises(ConfigError) as error:
        prices.parse(CLAUDE_ROW + rates, "the file")
    assert message in str(error.value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "needs at least one provider's section"),
        ('[OpenAI]\nurl = "x"\nas_of = "2026-11-20"\n', "OpenAI: expected a provider's section"),
        ('[openai]\nas_of = "2026-11-20"\n', "openai url: expected text"),
        ('[openai]\nurl = "x"\n', "openai as_of: expected a date"),
        (OPENAI, "[openai.models] needs at least one model"),
        (
            'as_of = "2026-11-20"\nsource = "x"\n[models."m"]\ninput = 1\noutput = 1\n',
            "this file is in the old format; run `scrimmage prices update`",
        ),
    ],
)
def test_a_price_file_without_proper_sections_is_rejected(text: str, message: str) -> None:
    with pytest.raises(ConfigError) as error:
        prices.parse(text, "the file")
    assert message in str(error.value)


def test_an_error_names_the_line_in_the_right_providers_section() -> None:
    text = OPENAI_SECTION + ANTHROPIC_SECTION.replace("input = 3\n", "input = 0\n")
    line = text.splitlines().index('[anthropic.models."shared"]') + 1
    with pytest.raises(ConfigError) as error:
        prices.parse(text, "the file")
    message = str(error.value)
    assert "the file anthropic models shared input: 0 is below 0.001" in message
    assert f"(line {line})" in message


def test_prices_update_lists_the_changes_of_each_provider() -> None:
    changed = ANTHROPIC_SECTION.replace("2026-11-25", "2026-12-01").replace("= 3\n", "= 3.5\n")
    old = prices.parse(OPENAI_SECTION + ANTHROPIC_SECTION, "old")
    new = prices.parse(OPENAI_SECTION + changed, "new")
    assert prices_update.diff_files(old, new) == [
        "openai: as of 2026-11-20, the new file is as of 2026-11-20",
        "  no price changed",
        "anthropic: as of 2026-11-25, the new file is as of 2026-12-01",
        "  changed shared: input 3 to 3.5",
    ]


def test_prices_update_lists_a_whole_section_that_was_added_or_removed() -> None:
    only_openai = prices.parse(OPENAI_SECTION, "one")
    both = prices.parse(OPENAI_SECTION + ANTHROPIC_SECTION, "both")
    unchanged = [
        "openai: as of 2026-11-20, the new file is as of 2026-11-20",
        "  no price changed",
    ]
    assert prices_update.diff_files(only_openai, both) == [
        *unchanged,
        "anthropic: section added, as of 2026-11-25",
        "  added shared: input 3, output 15, cache_write_5m 3.75",
        "  added claude-haiku-4-5: input 1, output 5",
    ]
    assert prices_update.diff_files(both, only_openai) == [
        *unchanged,
        "anthropic: section removed",
    ]


def test_check_warns_of_a_section_that_names_no_known_provider(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = write_project(tmp_path, team_file=OPENAI_SECTION + ANTHROPIC_SECTION)
    assert cli.main(["check", str(settings)]) == 0
    captured = capsys.readouterr()
    assert "  prices   OpenAI 2026-11-20, Anthropic 2026-11-25\n" in captured.out
    assert captured.err == ""

    misspelled = ANTHROPIC_SECTION.replace("[anthropic", "[antropic")
    (tmp_path / "scrimmage-runs" / "prices.toml").write_text(OPENAI_SECTION + misspelled)
    assert cli.main(["check", str(settings)]) == 0
    captured = capsys.readouterr()
    assert "[antropic] that names no provider Scrimmage knows" in captured.err
    assert "antropic prices as of 2026-11-25 (2 models)" in captured.out
