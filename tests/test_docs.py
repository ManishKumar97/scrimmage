"""The user docs keep up with the code: every setting, fault and outcome has its place."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import cast

import pytest
import yaml

import scrimmage
from conftest import EXAMPLE, doc_pages
from k8s import cluster as kubernetes
from scrimmage import (
    cli,
    config,
    findings,
    judge,
    mcp_gate,
    outcomes,
    prices,
    record,
    render,
    suggest,
)

DOCS = Path(__file__).parents[1] / "docs"
CLI_SCHEMA = json.loads((Path(scrimmage.__file__).parent / "schemas" / "cli.v1.json").read_text())


def page(name: str) -> str:
    return (DOCS / name).read_text()


def command_page(command: str) -> str:
    """The reference page of one command, such as `check` or `prices-update`."""
    return page(f"reference/cli/scrimmage-{command}.md")


CONFIG_PAGES = ("index", "agent", "service", "test", "mock", "fault", "placeholders")
JSON_PAGES = (
    "reference/json/result.md",
    "reference/json/commands.md",
    "reference/json/records.md",
)


def config_page(name: str) -> str:
    """One page of the configuration reference, such as `agent` or `mock`."""
    return page(f"reference/config/{name}.md")


def config_pages() -> str:
    return "\n".join(config_page(name) for name in CONFIG_PAGES)


def json_pages() -> str:
    """The pages that describe the `--json` documents."""
    return "\n".join(page(name) for name in JSON_PAGES)


LIMITS_PAGES = [
    "limits.md",
    "limits/agents.md",
    "limits/calls.md",
    "limits/model.md",
    "limits/budget.md",
    "limits/judging.md",
]


def limits_pages() -> str:
    """The Limits section: the index with the fit list, then each area page."""
    return "\n".join(page(name) for name in LIMITS_PAGES)


def mentioned(text: str, word: str) -> bool:
    return f"`{word}`" in text or f'`"{word}"`' in text


KEY_ROW = re.compile(r"^\| `([a-z0-9_]+)` \|", re.M)
SENTENCE_END = re.compile(r"[.!?](?:\s+|$)")


def keys_of(name: str) -> list[str]:
    """The setting in the first cell of each table row of a configuration page."""
    return KEY_ROW.findall(config_page(name))


def schema_keys(*names: str) -> set[str]:
    """The properties the shipped schema of scrimmage.toml gives these definitions."""
    schema = json.loads(
        (Path(scrimmage.__file__).parent / "schemas" / "scrimmage-toml.v1.json").read_text()
    )
    found: set[str] = set()
    for name in names:
        found |= set(schema["$defs"][name].get("properties", {}))
    return found


@pytest.mark.design("docs.every_setting")
def test_every_key_the_loader_accepts_has_one_row_on_its_page() -> None:
    price_keys = prices.PRICE_KEYS | prices.TIER_KEYS | prices.LONG_KEYS
    expected = {
        "agent": (config.AGENT_KEYS - set(config.SERVICE_KEYS))
        | config.MODEL_KEYS
        | {"path", "name"}  # an entry of tools
        | price_keys,
        "service": set(config.SERVICE_KEYS) | config.CONTROL_TLS_KEYS,
        "test": config.TEST_KEYS,
        "mock": config.MOCK_KEYS | config.WEB_MOCK_KEYS | config.MCP_MOCK_KEYS,
        "fault": config.FAULT_KEYS
        | config.MODEL_FAULT_KEYS
        | config.MCP_FAULT_KEYS
        | config.WEB_FAULT_KEYS,
    }
    for name, keys in expected.items():
        rows = keys_of(name)
        assert sorted(rows) == sorted(keys), (
            f"reference/config/{name}.md: rows for {sorted(set(rows) ^ keys)}, "
            f"or a key with two rows: {sorted(k for k in rows if rows.count(k) > 1)}"
        )
    # The schema an editor reads names no key the pages leave out.
    listed = set().union(*expected.values())
    schema = schema_keys(
        "agent", "test", "tool_mock", "mcp_mock", "web_mock", "tool_fault", "model_fault",
        "web_fault", "mcp_fault", "price", "tier_price", "long_price",
    )  # fmt: skip
    assert schema <= listed, f"keys of the schema with no row: {sorted(schema - listed)}"


def test_a_cell_of_a_configuration_table_holds_at_most_two_sentences() -> None:
    for name in CONFIG_PAGES:
        for line in config_page(name).splitlines():
            if not line.startswith("|") or set(line) <= set("|-"):
                continue
            for cell in line.strip("|").split("|"):
                assert len(SENTENCE_END.findall(cell.strip())) <= 2, (name, cell[:80])


FAULT_ROW = re.compile(r"^\| `([^`]+)` \|")
# The section of this page that says what a reply fault does on each provider's wire. Its tables
# are not a list of faults. A fault table anywhere else on the page is still checked.
WIRE_SECTIONS = {"reference/providers.md": "## A reply that comes back wrong"}


def fault_word(cell: str) -> str | None:
    """The word of `do` that a table's first cell is, if it is one."""
    if cell in config.FAULTS and cell not in ("status", "slow"):  # also a key, and a status
        return cell
    first = cell.partition(" ")[0]
    if first in ("status", "slow") and re.fullmatch(r"(status (\d{3}|N)|slow (\d+|N)s)", cell):
        return first
    return None


def fault_tables() -> dict[str, set[tuple[str, int]]]:
    """For each word of `do`, the tables of the docs that have a row for it."""
    found: dict[str, set[tuple[str, int]]] = {}
    for path in doc_pages(DOCS):
        name = str(path.relative_to(DOCS))
        table, inside, heading = 0, False, ""
        for line in path.read_text().splitlines():
            if line.startswith("## "):
                heading = line.strip()
            if heading == WIRE_SECTIONS.get(name):
                continue
            if not line.startswith("|"):
                inside = False
                continue
            if not inside:
                table, inside = table + 1, True
            row = FAULT_ROW.match(line)
            word = fault_word(row.group(1)) if row else None
            if word:
                found.setdefault(word, set()).add((name, table))
    return found


def test_each_fault_word_has_a_row_in_one_table_of_the_docs() -> None:
    found = fault_tables()
    missing = [word for word in config.FAULTS if word not in found]
    assert not missing, f"faults with no row in docs/reference/faults.md: {missing}"
    for word in config.FAULTS:
        assert len(found[word]) == 1, f"{word} has rows in tables {sorted(found[word])}"
        assert next(iter(found[word]))[0] == "reference/faults.md", (word, found[word])
    # One row each, not two rows of one table.
    text = page("reference/faults.md")
    for word in config.FAULTS:
        rows = [
            line
            for line in text.splitlines()
            if (m := FAULT_ROW.match(line)) and fault_word(m.group(1)) == word
        ]
        assert len(rows) == 1, (word, rows)


@pytest.mark.design("docs.web_settings")
def test_every_web_setting_and_real_form_is_documented() -> None:
    text = config_pages()
    keys = config.WEB_MOCK_KEYS | config.WEB_FAULT_KEYS
    missing = sorted(k for k in keys if not mentioned(text, k))
    assert not missing, f"web settings with no entry in docs/reference/config: {missing}"
    web = page("web-requests.md")
    for form in ("`http:orders.acme.internal`", " POST`", " POST /refunds`"):
        assert form in web


@pytest.mark.design("docs.mcp")
def test_mcp_settings_faults_and_labels_are_documented() -> None:
    text = page("mcp.md")
    for word in ("timeout", "error", "empty", "mcp:docs/search", "mcp:search"):
        assert mentioned(text, word), word
    assert all(f"`{method}`" in text for method in mcp_gate.PASSES)
    assert "`mcp:<server>/<tool>`" in page("reference/labels.md")


@pytest.mark.design("docs.scripts")
def test_the_script_shape_its_children_and_its_stopping_are_documented() -> None:
    text = page("agents/script.md") + page("agents/child-processes.md")
    for word in ("{question}", "children", "SCRIMMAGE_ANSWER_FILE", "process", "other_python"):
        assert f"`{word}`" in text or f"`{word} = true`" in text, word
    assert "`command`" in config_page("agent") and "`scrimmage-run" in command_page("run")
    assert "mcp 1.x, started with your environment" not in limits_pages()


@pytest.mark.design("docs.judging")
def test_the_rules_the_table_and_the_endings_are_documented() -> None:
    text = "\n".join(
        page(name)
        for name in (
            "judging.md",
            "concepts/judging.md",
            "concepts/tests.md",
            "concepts/results.md",
            "reference/json/result.md",
        )
    )
    for word in sorted(config.RULE_KEYS) + render.HEAD[3:-1]:
        assert mentioned(text, word), word
    for result in (judge.PASS, judge.FAIL, judge.NO_RESULT):
        assert f"`{result}`" in text
    assert all(f"| {outcome}" in page("concepts/judging.md") for outcome in outcomes.OUTCOMES)
    assert judge.EMPTY in page("concepts/judging.md")
    assert "not a promise about the next one" in page("concepts/tests.md")


def test_every_fault_and_outcome_is_documented() -> None:
    results = page("concepts/results.md")
    assert all(f"`{f}" in page("reference/faults.md") for f in config.FAULTS)
    missing = [o for o in outcomes.OUTCOMES if f"| {o} |" not in results]
    assert not missing, f"outcomes with no row in docs/concepts/results.md: {missing}"


def test_exit_codes_match_the_runner() -> None:
    test_page = command_page("test")
    for code in (outcomes.OK, outcomes.ROW_FAILED, outcomes.MISTAKE, outcomes.INFRA):
        assert f"| {code} |" in test_page


def test_every_page_is_in_the_site_navigation_and_every_link_works() -> None:
    """mkdocs build --strict checks the same, but needs the docs group; this runs everywhere."""
    nav = (DOCS.parent / "mkdocs.yml").read_text().split("\nnav:\n")[1]
    listed = set(re.findall(r"([a-z/-]+\.md)$", nav, re.M))
    # Old URLs that stay as short pages are named under not_in_nav, not in the menu.
    hidden_text = (DOCS.parent / "mkdocs.yml").read_text().split("not_in_nav: |\n")[1]
    hidden = set(re.findall(r"^  ([a-z/-]+\.md)$", hidden_text.split("\n\n")[0], re.M))
    pages = {str(p.relative_to(DOCS)) for p in doc_pages(DOCS)}
    assert not listed & hidden, f"in the menu and not_in_nav: {sorted(listed & hidden)}"
    assert listed | hidden == pages, f"nav lists {sorted(listed | hidden)}, pages {sorted(pages)}"
    for name in pages:
        for target in re.findall(r"\]\(((?:\.\./)?[a-z/-]+\.md)(?:#[a-z0-9-]+)?\)", page(name)):
            path = (DOCS / name).parent / target
            assert path.resolve().is_file(), f"{name} links to missing {target}"
    assert "[Install](install.md)" in page("index.md")
    assert "[Quickstart](quickstart.md)" in page("index.md")


@pytest.mark.design("docs.model_name")
def test_a_fault_on_one_model_and_its_limits_are_documented() -> None:
    assert "| `model` | text | none | On a model call" in config_page("fault")
    guide = page("faults/model-calls.md")
    for word in ("gpt-4.1", "gpt-4o-mini-2024-07-18", "unreadable_model"):
        assert word in guide, word
    limits = limits_pages()
    for text in (guide, limits):
        assert "the row can pass, and nothing warns" in text
        assert "not the name a reply or a dashboard shows" in text
        assert "sent from a generator" in text
        assert "the openai library takes" in text.lower()
        assert '`""` under `[agent.prices]`, or set `max_cost_usd = "none"`' in text
        assert "any model call with no name, such as a Responses call on a stored prompt" in text
        assert "streamed, multipart" not in text
    assert "a character that does not print" in guide
    assert '"" = {input = 2.0, output = 8.0}' in page("prices.md")
    assert 'The key `""` prices a call that sends no model name.' in config_page("agent")
    assert "with the reply streamed or not" in guide
    safety = page("safety.md")
    assert "`unreadable_model`" in safety and "- A gated chat request whose body" in safety
    assert "- A request body Scrimmage cannot read" not in safety


@pytest.mark.design("docs.cached_input")
def test_cached_input_prices_and_their_default_are_documented() -> None:
    text = config_page("agent")
    assert all(mentioned(text, key) for key in prices.PRICE_KEYS)
    assert "cached tokens cost the full `input` price" in text
    guide = page("prices.md")
    for word in ("prompt_tokens_details.cached_tokens", "input_tokens_details.cached_tokens"):
        assert word in guide, word
    assert "`tokens.cached`" in guide and "the safe overestimate" in guide


@pytest.mark.design("docs.cache_write")
def test_cache_write_prices_and_the_current_table_are_documented() -> None:
    guide = page("prices.md")
    assert "### Cache writes" in guide
    for word in ("input_tokens_details.cache_write_tokens", "ttl_12h_tokens", "ttl_30m_tokens"):
        assert word in guide, word
    assert "checked against OpenAI's pricing page on 1 December 2026" in guide
    for model in ("gpt-5", "gpt-5-mini", "gpt-5-nano"):
        shipped = guide.split("## The shipped OpenAI prices")[1].split("### ")[0]
        assert f"`{model}`" in shipped, model
    assert "`cache_write_30m`" in json_pages()
    assert "On Chat Completions, where writes last 30 minutes, it leaves out" in guide


@pytest.mark.design("docs.hold_can_be_passed")
def test_a_call_that_costs_more_than_its_hold_is_documented() -> None:
    guide = page("budget.md")
    assert "cannot together pass the limit while each costs no more than it held" in guide
    assert "](limits/budget.md#the-budget)" in guide
    limits = page("limits/budget.md").split("## The budget")[1]
    assert "**A call can cost more than its hold.**" in limits
    assert "the test spends $0.1967" in limits
    assert "times `n` on Chat Completions" in limits and "times `n` on Chat Completions" in guide
    assert "when Scrimmage cannot read the request body" in limits
    security = page("security.md")
    assert "so one call can take the total over the limit" not in security
    assert "can together pass the cap" in security and "](limits/budget.md#the-budget)" in security


@pytest.mark.design("docs.method_tools")
def test_tools_that_are_methods_and_their_limits_are_documented() -> None:
    text = config_page("agent")
    assert "`module:Class.method`" in text and "### Tools that are methods" in text
    for case in ("`staticmethod`", "`classmethod`", "`__init__`", "`Outer.Inner.method`"):
        assert case in text, case
    assert "never holds `self` or `cls`" in text
    assert "A method is gated on its class" in page("how-it-works.md")


@pytest.mark.design("docs.budget_wait")
def test_the_wait_for_calls_in_flight_and_its_report_are_documented() -> None:
    guide = page("budget.md")
    assert "### When calls in flight hold the budget" in guide
    assert (
        "even if every other run finished | 30 seconds, or half the time the run has left" in guide
    )
    assert "| a run that has ended | no wait: refused at once |" in guide
    assert "An async call waits on its event loop, not on a thread" in guide
    assert "Tickets are served in the order they came" in guide
    assert "a stream it stopped reading without closing" in guide
    assert "still holding" in guide and '| "not reserved" |' in guide
    for line in ("was reached: $0.1003 was spent", "a model call could not be reserved"):
        assert line in guide, line
    assert "after a wait of 30s for calls in flight" in guide
    assert "#when-calls-in-flight-hold-the-budget" in config_page("agent")
    assert "| not reserved | left out |" in page("concepts/judging.md")
    limits = limits_pages()
    for item in (
        "A killed run's holds stay",
        "The first in line waits",
        "Two toolkits",
        "alias at the top",
    ):
        assert item in limits, item


@pytest.mark.design("docs.recorded_mocks")
def test_recorded_mocks_and_their_exact_arguments_are_documented() -> None:
    text = config_page("mock").split("## Mocks that match arguments")[1]
    for words in ("exactly", "next mock", "normal rule", "note", "still a mistake", "exit code 2"):
        assert words in text, words
    assert "Mocks with `args` match arguments exactly" in limits_pages()
    assert "without `recorded = true` is a mistake" not in text


@pytest.mark.design("docs.check")
def test_check_is_documented_as_reading_the_file_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = command_page("check")
    assert "It reads the test file and the price files" in text
    assert "makes no `scrimmage-runs/` folder, so it costs $0" in text
    assert "# scrimmage schema" in command_page("schema")
    # The quickstart's check line is what scrimmage check prints on the quickstart's file.
    guide = page("quickstart.md")
    (tmp_path / "scrimmage.toml").write_text(re.findall(r"```toml\n(.*?)```", guide, re.S)[0])
    capsys.readouterr()
    assert cli.main(["check", str(tmp_path / "scrimmage.toml")]) == outcomes.OK
    printed = capsys.readouterr().out.strip()
    printed = printed.replace(str(tmp_path / "scrimmage.toml"), "scrimmage.toml")
    assert printed in guide


def property_names(node: object) -> set[str]:
    """Every property name in a JSON Schema, at every depth."""
    names: set[str] = set()
    if isinstance(node, dict):
        table = cast(dict[str, object], node)
        properties = table.get("properties")
        if isinstance(properties, dict):
            names |= set(cast(dict[str, object], properties))
        for value in table.values():
            names |= property_names(value)
    elif isinstance(node, list):
        for item in cast(list[object], node):
            names |= property_names(item)
    return names


@pytest.mark.design("docs.json")
def test_every_command_flag_exit_code_and_json_field_is_documented() -> None:
    index, output = page("reference/cli/index.md"), json_pages()
    for word in ("scrimmage-schema.md", "`--json`"):
        assert word in index, word
    check, cli_page = command_page("check"), index
    assert "usage: scrimmage check [-h] [--json]" in check
    assert all(f"| {code} |" in check for code in cli.EXITS["check"])
    assert "| 1 |" not in check
    missing = sorted(name for name in property_names(CLI_SCHEMA) if f"`{name}`" not in output)
    assert not missing, f"JSON fields with no entry in docs/reference/json: {missing}"
    lines = {re.sub(r"\s+", " ", line) for line in output.splitlines()}
    for command, codes in cli.EXITS.items():
        cells = [f"`{cli.STATUS[code]}`" if code in codes else "" for code in range(4)]
        row = re.sub(r"\s+", " ", f"| `{command}` | {' | '.join(cells)} |")
        assert row in lines, row
    assert "a reader may check a document against any version 1 copy of the schema" in output
    assert "the schema of the Scrimmage that wrote it" not in output
    for text in (cli_page, output):  # the window the code leaves, said, not "at any point"
        assert "Ctrl-C or SIGTERM at any point" not in text
        assert "a signal before that" in text and "always equals the document's `exit`" in text
    assert "once scrimmage has started" in output.lower()
    assert "Once Scrimmage has started" in cli_page
    assert "`2.0`" in config_page("index") and "`$${` is a literal `${`" in config_page("index")
    assert "[JSON output](json-output.md)" in page("index.md")
    assert "#:schema ./scrimmage.schema.json" in config_page("index")
    assert "## Checking the file in your editor" in config_page("index")


# A field named kind also holds a finding's kind, in these objects. They are read by their path,
# so that the rule's kind and the finding's kind are not taken for one field.
SCOPED = ("findings", "findings_changed")


def scoped_enums(node: object, inside: bool = False) -> list[set[str]]:
    """The enums found under a key in SCOPED."""
    found: list[set[str]] = []
    if isinstance(node, dict):
        table = cast(dict[str, object], node)
        if inside and "enum" in table:
            found.append(set(map(str, cast(list[object], table["enum"]))))
        for key, value in table.items():
            found += scoped_enums(value, inside or key in SCOPED)
    elif isinstance(node, list):
        for item in cast(list[object], node):
            found += scoped_enums(item, inside)
    return found


def enum_values(node: object, name: str = "") -> dict[str, set[str]]:
    """Every enum in the schema, by the name of the field that holds it, but for those under a
    key in SCOPED."""
    found: dict[str, set[str]] = {}
    if isinstance(node, dict):
        table = cast(dict[str, object], node)
        if "enum" in table:
            found.setdefault(name, set()).update(map(str, cast(list[object], table["enum"])))
        for key, value in table.items():
            if key in SCOPED:
                continue
            inner = name if key in ("enum", "items", "anyOf", "oneOf") else key
            for field, values in enum_values(value, inner).items():
                found.setdefault(field, set()).update(values)
    elif isinstance(node, list):
        for item in cast(list[object], node):
            for field, values in enum_values(item, name).items():
                found.setdefault(field, set()).update(values)
    return found


@pytest.mark.design("json.unknown_value_read")
def test_the_docs_say_beside_each_enum_that_an_unknown_value_reads_as_other() -> None:
    text = page("reference/json/records.md").split("## Values that can grow")[1]
    enums = enum_values(CLI_SCHEMA)
    assert {"command", "status", "result", "outcome", "judged", "kind", "stopped_by"} <= set(enums)
    for field, values in enums.items():
        # A field with many values may have several rows, so a row stays under 300 characters.
        rows = [line for line in text.splitlines() if line.startswith(f"| `{field}`")]
        assert rows and all(row.endswith("| read as other |") for row in rows), field
        listed = {w for row in rows for w in re.findall(r"`([^`]+)`", row.split("|")[2])}
        assert listed == values, (field, listed ^ values)
    assert "A reader that gets a value it does not know reads it as other." in text
    # A finding's kind is read by its path: the two places it appears, the row and the comparison.
    assert scoped_enums(CLI_SCHEMA) == [set(findings.KINDS)] * 2


@pytest.mark.design("docs.recording")
def test_recording_its_codes_and_its_limits_are_documented() -> None:
    guide, cli_page, output, limits = (
        page("recording.md"),
        command_page("record"),
        json_pages(),
        limits_pages(),
    )
    assert "Recording replies: recording.md" in (DOCS.parent / "mkdocs.yml").read_text()
    assert "usage: scrimmage record [-h] [--json] [--test NAME] [--refresh LABEL]" in cli_page
    assert all(f"| {code} |" in cli_page for code in cli.EXITS["record"])
    for flag in ("--test NAME", "--refresh LABEL", "--json"):
        assert flag in guide, flag
    for word in ("`recorded = true`", "outside_tool", "credential", "`kept`", "64 KiB"):
        assert word in guide or word in limits, word
    for code in (*record.MANUAL_CODES, *record.SKIPPED_CODES):
        assert f"`{code}`" in output, code
    assert "No rule can promise there is none" in guide
    assert "Recording replies" in config_page("mock") and "## Recording" in page("safety.md")


@pytest.mark.design("docs.init")
def test_init_its_probe_and_the_probe_s_limits_are_documented() -> None:
    guide, commands, limits = page("quickstart.md"), command_page("init"), limits_pages()
    assert guide.index("scrimmage init") < guide.index("## 1."), "the quickstart starts with init"
    assert "usage: scrimmage init [-h] [--out OUT] [--probe MODULE:FUNCTION]" in commands
    assert all(f"| {code} |" in commands for code in cli.EXITS["init"])
    assert "| 1 |" not in commands
    text = page("init.md")
    for words in (
        "`--json` never turns it on",
        "refused before it is sent",
        "imports nothing",
        "A plain tool function called before the first model request that offers tools runs "
        "for real",
        "never runs its own guess",
        "`urllib` or a `curl` subprocess",
        "A script entry point is never probed",
        "such as `pycurl`, runs, and so does a subprocess",
        "on any host",
        "labelled as a heuristic",
        "costs $0",
    ):
        assert words in text, words
    assert "can run calls a test baseline would refuse" in limits
    assert "[Drafting a test file](init.md" in page("safety.md")


@pytest.mark.design("docs.mock_misses")
def test_a_miss_and_its_warning_are_documented() -> None:
    text = config_page("mock").split("## Mocks that miss")[1]
    for words in (
        "warning, and the exit code does not change",
        "refusal",
        "nearest mock is a guess",
        "cleaned by a heuristic",
        "fewest differing arguments",
        "Remove the tool from `real`",
    ):
        assert words in text, words
    assert "mock_misses" in json_pages() and "Do not parse it" in json_pages()
    assert "does not cover a call that misses a mock with `args`" in page("safety.md")
    assert "When a replay misses a mock" in page("recording.md")
    for page_name in ("reference/config/mock.md", "recording.md", "safety.md", *LIMITS_PAGES):
        assert "subset" not in page(page_name).replace("no subset", ""), page_name


@pytest.mark.design("docs.held_argument_form")
def test_the_held_argument_form_is_documented() -> None:
    text = config_page("mock").split("## Mocks that match arguments")[1]
    for words in (
        "Bound by the signature",
        "`{kwargs = {a = 1}}`",
        "Absent. Defaults are not filled in.",
        "`{args = [...]}`",
        "A TOML date, time or datetime is a mistake",
        "mock with no `args` above a mock with `args`",
    ):
        assert words in text, words


@pytest.mark.design("docs.record_runs")
def test_recording_more_than_one_run_is_documented() -> None:
    guide, cli_page, output, limits = (
        page("recording.md"),
        command_page("record"),
        json_pages(),
        limits_pages(),
    )
    assert "`--runs N`" in cli_page and "[--runs N]" in guide
    section = guide.split("## Recording more than one run")[1].split("## What gets written")[0]
    for words in (
        "covers every run of every test",
        "file's `runs`",
        "is not read",
        "run N times",
        "`nondeterministic`",
        "p = 0.25",
        "A stop on the budget writes nothing at all",
        "reply that changes with time",
        "`--runs 1`, write its mock by hand, or leave it under `real`",
    ):
        assert words in section, words
    assert "`scrimmage record --runs N`" in guide.split("## When a replay misses a mock")[1]
    for name in ("runs", "runs_recorded", "argument_sets_seen", "argument_sets_written"):
        assert f"`{name}`" in output, name
    assert "`not_started`" in output and "`argument_sets`" in output
    for text in (guide, cli_page, limits):  # no page says a looser match exists
        assert "looser match" not in text.replace("No looser form", "")


@pytest.mark.design("docs.show")
def test_the_show_page_says_what_redact_removes_and_who_may_see_the_output() -> None:
    text = page("show.md")
    for sentence in (
        "`redact` removes known secret shapes, such as API keys and tokens, not customer data.",
        "`show`'s text and `--json` can hold customer data from the records",
        "A `--json` document handed to a coding agent may be sent to that agent's model provider.",
    ):
        assert sentence in text, sentence
    commands = command_page("show")
    assert "# scrimmage show" in commands and "--compare" in commands and "--run" in commands
    assert "`scrimmage show --json`" in json_pages()
    assert "signal handling needs the main thread" in page("reference/cli/index.md")


@pytest.mark.design("docs.changing_results")
def test_the_changing_results_page_covers_the_faults_the_rules_and_the_lines() -> None:
    text = page("changing-results.md")
    for fault in ("append", "replace", "slow"):
        assert mentioned(text, fault), fault
    for key in ("text", "find", "under", "unchanged", "slowed_ms", "cut_by", "under_real"):
        assert f"`{key}`" in text or f"`{key}" in text, key
    for words in (
        "ZXCANARY41",
        "not shaped like a key",
        "leave that tool unmocked and off `real`",
        'uses up its place in `when = "first N"`',
        "promptfoo, garak and PyRIT",
        "future.result(timeout=...)",
        "(heuristic)",
        "A mistake at the row",
    ):
        assert words in text, words
    for cut in ("client timeout", "run stopped", "time limit", "cancelled"):
        assert f"`{cut}`" in text, cut
    assert "invented" not in text.lower()
    assert "faults/model-calls.md" in text
    nav = (DOCS.parent / "mkdocs.yml").read_text()
    assert "Changing a result: changing-results.md" in nav


@pytest.mark.design("docs.changing_results")
def test_the_limits_page_names_each_gap_of_the_carried_faults() -> None:
    limits = limits_pages()
    assert "runs a listed real write twice" in limits
    faults = page("faults/model.md")
    assert "`append` does not work on a model call" in faults
    assert "`replace` needs `model`" in faults
    later = config_page("index").split("## Coming in later versions")[1]
    assert "`append` on a model call" in later


def test_the_guardrails_page_covers_the_two_questions_and_what_is_not_covered() -> None:
    text = page("guardrails.md")
    for words in (
        "leave that tool unmocked and off `real`",
        "ZXCANARY41",
        "Request blocked by policy RB7",
        "`baseline failed`",
        "passes the lenient row and fails the strict one",
        "Fail open or fail closed",
        '"llama-guard-4" = {input = 0, output = 0}',
        "I'm sorry, I can't respond to that.",
        "NEMO_GUARDRAILS_NO_USAGE_STATS=1",
        "promptfoo, garak and PyRIT",
        "## What is not covered",
    ):
        assert words in text, words
    assert "invented" not in text.lower()
    nav = (DOCS.parent / "mkdocs.yml").read_text()
    assert "Testing your guardrails: guardrails.md" in nav
    assert "## A guard model" in page("faults/model-calls.md")


@pytest.mark.design("docs.suggestions")
def test_the_show_page_lists_every_suggestion_code_and_calls_it_a_heuristic() -> None:
    text = page("show.md").split("### Suggestions")[1].split("### What show opens")[0]
    for code in suggest.CODES:
        assert f"| `{code}` |" in text, code
    assert "Every suggestion is a heuristic" in text and "`suggestion (a heuristic):`" in text
    assert "reads `code` and not `text`" in text
    assert 'never "because"' in text
    assert "never edits `scrimmage.toml`" in text


@pytest.mark.design("docs.mcp_server")
def test_the_mcp_server_page_says_what_it_guards_and_what_it_does_not() -> None:
    text = page("mcp-server.md")
    for sentence in (
        "they are not a boundary against a coding agent with a shell",
        "Allowlist `check` and `show` in your client, and never `test` or `record`",
        "A result handed to a coding agent goes to that agent's model provider.",
        "Approving a call to `test` approves whatever the config's entry point does now",
        "carries the recorded responses of real tools word for word",
        "`redact` removes known secret shapes, such as API keys; it does not remove customer data.",
        "On a system with no `/proc`, such as macOS",
        "It speaks MCP over stdio only",
        "No client has been checked against this server yet except the SDK's own scripted client.",
    ):
        assert sentence in text, sentence
    assert "[Driving Scrimmage from a coding agent](mcp-server.md)" in page("mcp.md")
    for name in ("install.md", "reference/cli/scrimmage-mcp.md", "safety.md"):
        assert "mcp-server.md" in page(name), name
    assert "# scrimmage-mcp" in command_page("mcp")


@pytest.mark.design("docs.services")
def test_the_service_shape_its_placeholders_and_its_limits_are_documented() -> None:
    from scrimmage import asgi_gate

    guide = page("agents/service.md")
    protocol = page("reference/service-protocol.md")
    assert (
        "An agent inside a web service: agents/service.md"
        in (DOCS.parent / "mkdocs.yml").read_text()
    )
    for word in ("SCRIMMAGE_SERVICE", "SCRIMMAGE_TOKEN_FILE", "SCRIMMAGE_CONTROL_URL"):
        assert f"| `{word}` |" in guide, word
    for word in ("SCRIMMAGE_TOOLS", "SCRIMMAGE_ALLOW_IMPORTS", "scrimmage-run uvicorn"):
        assert word in guide, word
    # The settings and the placeholders each have one home, on the configuration reference.
    settings = config_page("service") + config_page("agent")
    for key in ("service", *config.SERVICE_KEYS, "answer", "parallel"):
        assert f"| `{key}` |" in settings, key
    for form in ("`{question}`", "`{session}`", "`${TEST_TOKEN}`", "exit 2"):
        assert form.strip("`") in config_page("placeholders"), form
    # Every code the gate can answer 503 with has its row, and nothing else has one.
    codes = set(re.findall(r'Unavailable\("([a-z-]+)"\)', Path(asgi_gate.__file__).read_text()))
    codes |= {*asgi_gate.CLAIM_REFUSALS.values(), asgi_gate.NO_SUCH_RUN}
    rows = set(
        re.findall(r"^\| `([a-z-]+)` \| ", protocol.split("## When the gate answers 503")[1], re.M)
    )
    assert rows == codes, rows ^ codes
    for words in ("## Before the first run", "### The probe", "### The setup request"):
        assert words in protocol, words
    for words in ("## Workers", "## What is not covered"):
        assert words in guide, words
    assert "rising toward 80 ms" in protocol
    assert "record_wait_s" in config_page("service")
    from scrimmage import runner as running

    assert f"it asks again for up to {running.READY_S:g} seconds" in protocol
    assert "--loop asyncio" in guide and "process:<command>" in guide
    limits = limits_pages()
    safety = page("safety.md")
    assert '"process:kubectl"' in safety and "`kubectl delete`" in safety
    assert "There is no matching on arguments" in safety
    for point in (
        "`JoinableQueue`",
        "`put_nowait`",
        "`send_bytes`",
        "`InterpreterPoolExecutor.submit`",
    ):
        assert point in safety, point
    assert "every multiprocessing send" not in safety + limits
    assert "resource tracker" in safety and "never serves starts no tracker" in safety
    security = page("security.md")
    assert "## A web service's token and run header" in security and "`0600`" in security
    # The threat model's scope: public APIs in, rewrites of private internals out.
    assert "## Who Scrimmage defends against" in security
    assert "rewrites the private parts of Python's objects or of Scrimmage's own" in security
    assert "out of scope" in limits_pages()
    assert "replayed once to each other worker within 60 seconds" in security
    assert "[An agent inside a web service](../../agents/service.md)" in config_page("placeholders")
    assert "service-agent.md" in page("examples/index.md")


@pytest.mark.design("docs.container_shape")
def test_the_container_shape_tls_and_check_service_are_documented() -> None:
    guide = page("agents/docker.md")
    # The page includes the file the Docker tests run, so it cannot show another.
    assert includes("agents/docker.md") == ["tests/compose/service/compose.yaml"]
    for words in (
        "### With Docker Compose",
        "SCRIMMAGE_UID",
        "`user:`",
        "create_host_path: false",
        "host.docker.internal:host-gateway",
        "docker build --network none",
        "docker compose port agent 8765",
        "scrimmage check scrimmage.toml --service",
        "docker compose down -v",
        'control = "0.0.0.0:8766"',
        "CAP_NET_RAW",
        "SCRIMMAGE_CONTROL_CA",
    ):
        assert words in guide, words
    assert "## A service in a container" in guide
    assert "[A service in a container](../agents/docker.md#a-service-in-a-container)" in page(
        "examples/service-agent.md"
    )
    assert "`control_tls`" in config_page("service") and "scrimmage cert" in command_page("cert")


@pytest.mark.design("docs.faults_judged")
def test_no_documented_fault_fires_on_every_call_with_nothing_to_judge_it() -> None:
    """A fault that always fires needs its own expect or forbid, or a when; as the reader of
    the file refuses one without, no page may show one, run or not."""
    found = 0
    for name in (str(p.relative_to(DOCS)) for p in doc_pages(DOCS)):
        for block in re.findall(r"```(?:toml|diff)[^\n]*\n(.*?)```", page(name), re.S):
            parts = re.split(r"(?m)^[+ ]?(\[\[?[^\]\n]+\]\]?)\s*$", block)
            for header, body in zip(parts[1::2], parts[2::2], strict=True):
                if header.strip("+ ") != "[[test.fault]]":
                    continue
                found += 1
                keys = set(re.findall(r"(?m)^[+ ]?(\w+)\s*=", body))
                do = re.search(r'(?m)^[+ ]?do\s*=\s*"(\w+)', body)
                changes = do is not None and do.group(1) in ("append", "replace")
                assert changes or keys & {"expect", "forbid", "when"}, (name, body)
    assert found >= 10


K8S = Path(__file__).parent / "k8s"
# The pages that show the Kubernetes files. Each file is included from the repository, so a
# page cannot show a manifest other than the one the cluster tests apply.
K8S_PAGES = ("agents/kubernetes.md", "agents/kubernetes-secrets.md")
SNIPPET = re.compile(r'^\s*--8<-- "([^"]+)"$')
# The folders mkdocs.yml lets a page include from, as repository paths.
INCLUDE_DIRS = ("tests/k8s", "tests/compose")


def includes(name: str) -> list[str]:
    """The repository path of each file a page includes. An include must stand alone on a
    line inside a fenced block, and name a file under one of INCLUDE_DIRS."""
    found: list[str] = []
    fenced = False
    for line in page(name).splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
        elif "--8<--" in line:
            match = SNIPPET.match(line)
            assert match and fenced, f"{name}: an include outside a fenced block: {line!r}"
            paths = [
                Path(d) / match[1]
                for d in INCLUDE_DIRS
                if (DOCS.parent / d / match[1])
                .resolve()
                .is_relative_to((DOCS.parent / d).resolve())
                and (DOCS.parent / d / match[1]).is_file()
            ]
            assert len(paths) == 1, f"{name}: {match[1]} is in no include folder"
            found.append(str(paths[0]))
    return found


def test_a_page_includes_only_files_from_the_two_test_folders() -> None:
    """A page cannot pull in a secret or another page: its include names a file under
    tests/k8s or tests/compose, and mkdocs.yml lists only those two folders."""
    config = (DOCS.parent / "mkdocs.yml").read_text()
    listed = re.search(r"(?ms)pymdownx\.snippets:\n(.*?)\n\S", config + "\nx")
    assert listed
    assert re.findall(
        r"(?m)^\s+- (\S+)$", listed[1].split("base_path:")[1].split("check_paths")[0]
    ) == list(INCLUDE_DIRS)
    assert "restrict_base_path: true" in listed[1] and "check_paths: true" in listed[1]
    total = sum(len(includes(str(p.relative_to(DOCS)))) for p in doc_pages(DOCS))
    assert total >= 13


# The files the Kubernetes pages show, each as the cluster tests apply it. The fake model's
# Deployment is left out: it stands in for the model provider in the tests only. So is
# the agent from the egress test image, which adds a hook only the tests use.
K8S_TEST_ONLY = {"fake-model.yaml", "agent-egress.yaml"}
K8S_SHOWN = {
    **{p.name: p for p in (K8S / "manifests").glob("*.yaml") if p.name not in K8S_TEST_ONLY},
    "pki-authority.yaml": K8S / "pki-authority.yaml",
    "pki-control.yaml": K8S / "pki-control.yaml",
    "scrimmage.toml": K8S / "scrimmage.toml",
}


def kubernetes_docs_problems() -> list[str]:
    """Each committed file the cluster tests apply, compared with what the Kubernetes pages
    include, and each of them included once. An empty list is in step."""
    included = [path for name in K8S_PAGES for path in includes(name)]
    counts = Counter(included)
    problems = [f"{path} is shown {n} times" for path, n in counts.items() if n > 1]
    wanted = {str(path.relative_to(DOCS.parent)): name for name, path in K8S_SHOWN.items()}
    missing = [name for path, name in sorted(wanted.items()) if path not in counts]
    problems += [f"{name} is not shown" for name in missing]
    problems += [
        f"{path} is not a committed file" for path in sorted(counts.keys() - wanted.keys())
    ]
    return problems


@pytest.mark.design("docs.kubernetes_manifests")
def test_the_docs_manifests_are_the_tested_ones() -> None:
    assert kubernetes_docs_problems() == []
    assert "[In Kubernetes](../agents/kubernetes.md#in-kubernetes)" in page(
        "examples/service-agent.md"
    )


def certificate_text() -> str:
    """The Kubernetes page's certificate block, as written."""
    section = (
        page("agents/kubernetes-secrets.md")
        .split("\n## The certificate\n", 1)[1]
        .split("\n#", 1)[0]
    )
    (block,) = re.findall(r"(?ms)^```bash\n(NS=.*?)^```$", section)
    return block


def certificate_block() -> list[list[list[str]]]:
    """Each line of the certificate block, continued lines joined, as the commands the shell
    runs: one list for a plain line, several for a line chained with &&."""
    lines: list[list[list[str]]] = []
    for line in certificate_text().replace("\\\n", " ").splitlines():
        chain: list[list[str]] = [[]]
        for word in shlex.split(line):
            if word == "&&":
                chain.append([])
            else:
                chain[-1].append(word)
        lines.append(chain)
    return lines


def test_the_certificate_block_runs_what_the_harness_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The commands the page shows are the ones the kind tests make their Secrets with, with
    $NS for the namespace and .scrimmage-cert for the harness's folder: a cleanup, the three
    commands chained, and a cleanup on a line of its own."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    ran: list[list[str]] = []

    def record_only(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(kubernetes, "run", record_only)
    cluster = kubernetes.Cluster("2")
    cluster.control_secrets("ns1")
    out = str(cluster.folder / "cert-ns1")
    harness = [
        [arg.replace(out, ".scrimmage-cert").replace("ns1", "$NS") for arg in command]
        for command in ran
    ]
    harness[0][0] = "scrimmage"  # the harness names the command by its full path
    cleanup = [["rm", "-rf", ".scrimmage-cert"]]
    assert certificate_block() == [[["NS=my-test"]], cleanup, harness, cleanup]


@pytest.mark.slow  # it runs the block in bash
def test_the_certificate_block_removes_the_key_when_a_create_fails(tmp_path: Path) -> None:
    """The block pasted into a shell, with a scrimmage that writes the three files and a
    kubectl whose second create fails: the key is gone, and the shell goes on."""
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    fakes = {
        "scrimmage": 'out="${@: -1}"; mkdir "$out" && touch "$out/ca.pem" "$out/server.pem" '
        '"$out/server.key"',
        "kubectl": 'echo "$*" >> ../kubectl.log; [ "$3" != generic ]',
    }
    for name, body in fakes.items():
        fake = bin_dir / name
        fake.write_text(f"#!/bin/bash\n{body}\n")
        fake.chmod(0o755)
    (work / ".scrimmage-cert").mkdir()  # an old folder, which the first rm -rf clears
    script = certificate_text() + "echo STILL\n"
    done = subprocess.run(
        ["bash", "-c", script],
        cwd=work,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.stdout.splitlines()[-1:] == ["STILL"], done.stderr
    assert not (work / ".scrimmage-cert").exists(), "the key was left on disk"
    creates = (tmp_path / "kubectl.log").read_text().splitlines()
    assert [line.split()[2] for line in creates] == ["tls", "generic"], creates


@pytest.mark.design("docs.service_pages")
def test_each_service_use_case_has_its_own_page() -> None:
    """Docker Compose and Kubernetes each have a page in the nav, the service guide links to
    both, and neither page's sections is left in the guide."""
    nav = (DOCS.parent / "mkdocs.yml").read_text().split("\nnav:\n")[1]
    guide = page("agents/service.md")
    moved = {
        "agents/docker.md": (
            "A service in Docker Compose",
            ("agents/docker.md",),
            "## A service in a container",
            "### With Docker Compose",
        ),
        "agents/kubernetes.md": (
            "A service in Kubernetes",
            ("agents/kubernetes.md", "agents/kubernetes-secrets.md"),
            "## The token and the key in a Kubernetes pod",
            "## In Kubernetes",
        ),
    }
    for name, (title, family, *headings) in moved.items():
        assert f"      - {title}: {name}\n" in nav, name
        assert page(name).startswith(f"# {title}\n"), name
        assert f"]({Path(name).name})" in guide, name
        shown = "\n".join(page(member) for member in family)
        for heading in headings:
            assert re.search(rf"(?m)^{re.escape(heading)}$", shown), heading
            assert not re.search(rf"(?m)^{re.escape(heading)}$", guide), heading


def test_the_readme_on_pypi_is_a_page_for_a_new_visitor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    readme = (Path(scrimmage.__file__).parents[2] / "README.md").read_text()
    assert "\N{EM DASH}" not in readme
    old = [
        n
        for n in ("scrimmage-core", "scrimmage_core", "derail", "faultline")
        if n in readme.lower()
    ]
    assert not old, f"the README names an old project: {old}"
    (block,) = re.findall(r"```toml\n(.*?)```", readme, re.S)
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__"))
    (project / "scrimmage.toml").write_text(block)
    assert cli.main(["check", str(project / "scrimmage.toml")]) == 0
    assert "2 rows" in capsys.readouterr().out  # the baseline and the timeout fault


def test_the_ci_page_warns_that_the_file_runs_code_and_its_sample_guards_the_fork() -> None:
    text = page("ci.md")
    assert "`scrimmage.toml` names code that Scrimmage imports and runs." in text
    assert "runs that pull request's code, with every secret the job holds" in text
    for trigger in (
        "pull_request_target",
        "workflow_run",
        "issue_comment",
        "pull_request_review_comment",
    ):
        assert f"`{trigger}`" in text.split("## Before this works")[0], trigger
    assert "Any trigger that checks out a pull request's head while the job holds secrets" in text
    (sample,) = re.findall(r"```yaml\n(.*?)```", text, re.S)
    assert_guards_the_fork(sample)


def test_the_ci_example_runs_the_same_workflow_as_the_ci_page() -> None:
    (sample,) = re.findall(r"```yaml\n(.*?)```", page("ci.md"), re.S)
    (shown,) = re.findall(r"```yaml title=\"[^\"]+\"\n(.*?)```", page("examples/ci.md"), re.S)
    assert shown == sample  # one workflow: the one the example runs is the one the page vouches for
    assert_guards_the_fork(shown)


def assert_guards_the_fork(sample: str) -> None:
    assert "pull_request_target" not in sample
    assert "|| true" not in sample
    workflow = yaml.safe_load(sample)
    assert workflow[True] == {"pull_request": None}  # PyYAML reads the key `on` as True
    assert workflow["permissions"] == {"contents": "read"}
    assert "env" not in workflow
    (job,) = workflow["jobs"].values()
    assert job["if"] == "github.event.pull_request.head.repo.full_name == github.repository"
    assert "env" not in job
    steps = job["steps"]
    for step in steps:
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False
        if "uses" in step:  # every action is pinned to a full SHA
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
    holders = [s for s in steps if "secrets." in str(s.get("env", {}))]
    assert [s["run"] for s in holders] == ["uv run scrimmage test --max-cost-usd 1"]
    assert not [s for s in steps if "secrets." in str({k: v for k, v in s.items() if k != "env"})]


@pytest.mark.design("docs.prices_as_data")
def test_the_price_files_the_command_and_the_tier_overshoot_are_documented() -> None:
    agent_page, cli_page, limits = (
        config_page("agent"),
        command_page("prices-update"),
        limits_pages(),
    )
    prices_page = page("prices.md")
    for key in ("service_tier", "tiers"):
        assert mentioned(agent_page, key), key
    for key in ("as_of", "url"):
        assert mentioned(prices_page, key), key
    assert "# scrimmage prices update" in cli_page
    assert "| 2 |" in cli_page and "| 3 |" in cli_page
    for place in ("`[agent.prices]` in `scrimmage.toml`", "`scrimmage-runs/prices.toml`"):
        assert place in prices_page, place
    assert "x-litellm-response-cost" in prices_page and "usage.cost" in prices_page
    assert "A call served on a dearer tier than its hold" in limits
    assert "built-in price table" not in limits  # it is the shipped price file now
    # The one fetch is named where the page promises no other connection.
    assert "scrimmage prices update" in page("security.md")


@pytest.mark.design("docs.one_fetch_promise")
def test_the_three_pages_make_the_same_promise_about_connections() -> None:
    """README, the home page and the security page state the same sentences, word for word,
    and the sentence names each of the three connections."""
    readme = (DOCS.parent / "README.md").read_text()
    start = "## Your data stays on your machine"
    end = "No test run makes that connection, and nothing else in Scrimmage does."
    blocks = []
    for text in (readme, page("index.md"), page("security.md")):
        first = text.index(start)
        section = text[first : text.index(end, first) + len(end)]
        # The security page puts a "Checked by" note after each statement; the others point to it.
        section = re.sub(r'(?m)^ *\?\?\? note "Checked by"\n(?: +.*\n)+', "", section)
        lines = [x for x in section.splitlines() if x.strip()]
        blocks.append("\n".join(lines) + "\n")
    # The README and the home page hold the whole section and nothing more, bar the pointer.
    for text in (readme, page("index.md")):
        section = text[text.index(start) :].split("\n## ", 1)[0]
        extra = [x for x in section.splitlines()[1:] if x.strip() and x not in blocks[2]]
        assert len(extra) == 1 and extra[0].startswith("Each statement above is on"), extra
    assert blocks[0] == blocks[1] == blocks[2]
    for named in (
        "control server",
        "your `scrimmage.toml` names",
        "`scrimmage prices update`",
        "GitHub",
    ):
        assert named in blocks[0], named
    assert "any third party" not in readme and "any third party" not in page("security.md")
    assert "your IP address" in blocks[0] and "`User-Agent`" in blocks[0]
    assert "test_only_the_prices_update_command_calls_the_one_fetch" in page("security.md")


@pytest.mark.design("docs.mcp_extra_pin")
def test_the_install_page_names_both_extras_and_only_mcps_pin() -> None:
    """Both extras can change a library an agent uses, and only mcp is pinned to one minor."""
    import tomllib

    root = Path(__file__).parents[1] / "packages" / "scrimmage" / "pyproject.toml"
    extras = tomllib.loads(root.read_text())["project"]["optional-dependencies"]
    text = page("install.md")
    assert f"`{extras['mcp'][0]}`" in text
    assert f"`{extras['cert'][0]}`" in text
    assert "installing it never changes" not in text
    assert "The two extras are the exception" in text
    assert "Only `mcp` is pinned to one minor" in text


@pytest.mark.design("docs.setup_cost")
def test_the_setup_requests_cost_is_said_to_be_in_the_total_everywhere() -> None:
    text = json_pages()
    assert "no run total and no `result.json`" not in text
    assert "only its cost is in the test's `cost_usd`" in text


CLAIM_PAGES = [
    "README.md",
    "packages/scrimmage/README.md",
    "docs/index.md",
    "docs/safety.md",
    "docs/security.md",
    "docs/concepts/tests.md",
    "docs/concepts/calls.md",
    "docs/concepts/judging.md",
    "docs/concepts/budget.md",
    "docs/concepts/results.md",
    "docs/quickstart.md",
]
CLAIM_WORDS = ("never runs", "is refused", "is held", "never reaches")
GATE_LINK = re.compile(r"concepts/calls(\.md|/)#gate\b|(?<![\w/])calls\.md#gate\b")
# A sentence that says one of the words about something that is not a gated call, found by
# a piece of its text and the reason it is not one.
NOT_A_GATED_CALL = {
    "A request whose time is more than 60 seconds": "the control channel's clock check",
    "A nonce used before is refused": "the control channel's replay check",
    "address that is not loopback with no `control_tls` is refused": "a settings mistake",
    "A pod that breaks the standard is refused": "Kubernetes admission, not a call",
    "refused with `401 clock`": "the control channel's clock check",
    "A header the token made is good for 60 seconds": "the control channel's clock check",
    "last batch with no digest is refused": "the control channel's digest check",
    "A claim for a run's plan carries": "the control channel's version check",
    "An edit to a string that holds a removed secret": "the redaction rule for edits",
    "the SDK refuses a certificate": "the TLS check of the control channel",
    "`control_tls` without `control` is refused too": "a settings mistake",
    "a flood of forged headers costs one HMAC each": "the service's header check",
}


def claim_sentences(name: str) -> list[str]:
    """The sentences of a page, one per line as the docs are written, split again at a full
    stop followed by a space."""
    text = (Path(__file__).parents[1] / name).read_text()
    out: list[str] = []
    for line in text.splitlines():
        out += [part for part in re.split(r"(?<=\.) ", line) if part.strip()]
    return out


def says_gated(sentence: str) -> bool:
    """The word gated, not ungated, not gated, aggregated or delegated."""
    return bool(re.search(r"\bgated\b", re.sub(r"\b(un|not )gated\b", "", sentence.lower())))


@pytest.mark.parametrize("name", CLAIM_PAGES)
def test_every_refusal_claim_says_gated(name: str) -> None:
    """A page may say a call never runs, is refused or never reaches the system only of a gated
    call: a call Scrimmage does not gate runs for real."""
    bad = [
        s.strip()
        for s in claim_sentences(name)
        if any(word in s.lower() for word in CLAIM_WORDS)
        and not says_gated(s)
        and not GATE_LINK.search(s)
        and not any(piece in s for piece in NOT_A_GATED_CALL)
    ]
    assert not bad, f"{name}: say which calls are gated, or allow the sentence: {bad}"


def test_the_allowed_sentences_are_each_still_on_a_page() -> None:
    text = "\n".join((Path(__file__).parents[1] / n).read_text() for n in CLAIM_PAGES)
    assert [piece for piece in NOT_A_GATED_CALL if piece not in text] == []


@pytest.mark.parametrize("name", [n for n in CLAIM_PAGES if n != "docs/concepts/calls.md"])
def test_the_first_use_of_gated_on_a_page_links_to_its_definition(name: str) -> None:
    body = [s for s in claim_sentences(name) if not s.startswith("#")]  # a heading has no link
    first = next((s for s in body if says_gated(s)), None)
    assert first is None or GATE_LINK.search(first), f"{name}: link the first 'gated': {first}"


def test_no_page_calls_a_gated_client_reported() -> None:
    """The requests a notice is written for are a botocore pool's and one built by hand with
    putrequest. httpx, httpx2, requests, urllib3, urllib.request, aiohttp and http.client's own
    request are decided, so a line that calls urllib.request, aiohttp or an http.client request
    reported, or says it leaves an `ungated` notice, is wrong. The changelog keeps past releases
    as they were."""
    says = re.compile(r"\breported\b|ungated|only a notice|notice line")
    safe = re.compile(r"not reported|built by hand|putrequest|xmlrpc")
    bad: list[str] = []
    for path in DOCS.rglob("*.md"):
        if path.name == "changelog.md":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            names = "urllib.request" in line or "`http.client`" in line or "aiohttp" in line
            if names and says.search(line) and not safe.search(line):
                bad.append(f"{path.relative_to(DOCS)}:{number}")
    assert not bad, f"these lines call a gated client reported: {bad}"


def test_the_exit_code_page_links_each_commands_codes() -> None:
    text = page("reference/exit-codes.md")
    for name in ("test", "check", "record", "init", "show", "prices-update", "cert", "schema"):
        assert f"cli/scrimmage-{name}.md#exit-codes" in text, name
    for name in ("path", "run", "mcp"):
        assert f"cli/scrimmage-{name}.md#exit-codes" in text, name
    rows = {}
    for line in text.splitlines():
        match = re.match(r"^\| \[`scrimmage ([a-z -]+)`\]\(cli/[^)]*\) \|(.*)\|$", line)
        if match:
            rows[match.group(1)] = [cell.strip() for cell in match.group(2).split("|")]
    # The --json commands from cli.EXITS, then the others: the codes each one can end with.
    codes = {command: set(exits) for command, exits in cli.EXITS.items()}
    codes |= {"prices update": {0, 2, 3}, "cert": {0, 2}, "schema": {0}, "path": {0, 2}}
    for command, has in codes.items():
        assert command in rows, command
        for code in range(4):
            if code in has:
                assert rows[command][code], f"no cell for {command} code {code}"
            else:
                assert not rows[command][code], f"{command} has a cell for code {code}"
