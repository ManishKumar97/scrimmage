"""Every public docs page keeps to a length, a line width and a plain voice.

A page that needs more than its kind's length has its own cap in LIMITS, with the reason.
No page may use a team or history word, and no line outside code may pass MAX_LINE.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"

EXEMPT = {"schemas.md", "changelog.md"}
EVIDENCE = ("real-runs/",)
HOW_TO_LIMIT = 200
EXAMPLE_LIMIT = 120
LIMITS = {
    "index.md": 60,
    "quickstart.md": 232,  # a tutorial that shows every file, command and output of the example
    "install.md": 102,  # one section for each way to install and each check that it worked
    "init.md": 196,  # one run of init on your code, its draft and each way the probe ends
    "concepts.md": 120,
    "concepts/tests.md": 120,
    "concepts/calls.md": 120,
    "concepts/judging.md": 120,
    "concepts/budget.md": 100,
    "concepts/results.md": 100,
    "how-it-works.md": 150,
    "examples/index.md": 50,
    # Two outputs that end in the real warnings a looping test prints.
    "examples/budget.md": 130,
    # The recorded file is shown in full, because a test compares it with what record wrote.
    "examples/recording.md": 140,
    # Two real outputs, one for the crash and one for the refused write, each with its fix.
    "examples/unknown-tool-result.md": 145,
    "agents/function.md": 120,
    "agents/script.md": 120,
    "agents/child-processes.md": 120,
    "agents/langgraph.md": 150,
    "agents/deep-agents.md": 150,
    "agents/openai-agents.md": 150,
    "faults/model.md": 200,
    "faults/model-calls.md": 200,
    "reference/cli/index.md": 80,
    "reference/cli/scrimmage-test.md": 120,
    "reference/cli/scrimmage-check.md": 120,
    "reference/cli/scrimmage-record.md": 120,
    "reference/cli/scrimmage-init.md": 120,
    "reference/cli/scrimmage-show.md": 120,
    "reference/cli/scrimmage-prices-update.md": 120,
    "reference/cli/scrimmage-cert.md": 120,
    "reference/cli/scrimmage-schema.md": 120,
    "reference/cli/scrimmage-path.md": 120,
    "reference/cli/scrimmage-run.md": 120,
    "reference/cli/scrimmage-mcp.md": 120,
    "configuration.md": 40,
    "json-output.md": 40,
    "reference/config/index.md": 80,
    "reference/config/agent.md": 230,  # one short paragraph for each key under its table
    "reference/config/service.md": 200,
    "reference/config/test.md": 150,
    "reference/config/mock.md": 175,  # the mock rules and how a value is built keep their full text
    "reference/config/fault.md": 150,
    "reference/config/placeholders.md": 100,
    "reference/faults.md": 150,
    "reference/labels.md": 100,
    "reference/exit-codes.md": 60,
    "reference/service-protocol.md": 160,  # four error messages stand as code blocks
    "reference/providers.md": 300,  # the wire form of each fault on three APIs is one reader's need
    "reference/write-check.md": 120,
    "reference/evaluator.md": 80,
    "reference/findings.md": 120,
    # The envelope, the test document and a comparison are one reader's need, so one page.
    "reference/json/result.md": 280,
    "reference/json/commands.md": 230,
    "reference/json/records.md": 100,
    "limits.md": 60,
    # A claim, then the tests that check it in a collapsed note: the notes are most of the lines.
    "safety.md": 878,
    "security.md": 997,
    "changing-results.md": 283,  # an attack as a fault, each kind of change, what the record shows
    "guardrails.md": 352,  # an example guard, how a row is read, fail open or closed
    "budget.md": 237,  # the hold, each line a refusal prints and the settings that change it
    "prices.md": 235,  # where a price comes from and the rates of each provider
    "show.md": 219,  # the result file, the show command and the comparison of two tests
    "recording.md": 220,  # what a recording writes, what it never writes and what it removes
    "limits/agents.md": 338,  # one bullet for each limit, grouped by how the agent runs
    "limits/calls.md": 307,  # one bullet for each limit, grouped by tools, MCP and web requests
}
MAX_LINE = 300

HISTORY = ("as before", "used to", "no longer", "before this release", "until the first release")
TEAM = (
    "harness",
    "release check",
    "real-model check",
    "the tests use",
    "our",
    "we",
    "this repository tests",
)
# The benchmark page is evidence of the team's own runs, so it may speak as the team.
WORDS_EXEMPT = {"benchmarks.md"}

# A table row cannot wrap, so a row over MAX_LINE is counted: the page may have no more of them.
WIDE_TABLE_ROWS = {"security.md": 3}


def pages() -> list[str]:
    nav = (ROOT / "mkdocs.yml").read_text().split("\nnav:\n", 1)[1]
    found = re.findall(r"[\w/.-]+\.md\b", nav)
    return [
        page
        for page in dict.fromkeys(found)
        if page not in EXEMPT and not page.startswith(EVIDENCE)
    ]


def prose(page: str) -> list[tuple[int, str]]:
    """The numbered lines of a page outside fenced code."""
    kept = []
    fenced = False
    for number, line in enumerate((DOCS / page).read_text().splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            kept.append((number, line))
    return kept


def limit(page: str) -> int:
    if page in LIMITS:
        return LIMITS[page]
    if page.startswith("examples/"):
        return EXAMPLE_LIMIT
    return HOW_TO_LIMIT


def words(page: str) -> set[str]:
    text = "\n".join(line for _, line in prose(page)).lower()
    return {w for w in (*TEAM, *HISTORY) if re.search(rf"\b{re.escape(w)}\b", text)}


def test_the_navigation_lists_pages() -> None:
    assert len(pages()) > 40
    assert all((DOCS / page).is_file() for page in pages())


@pytest.mark.parametrize("page", pages())
def test_a_page_keeps_to_its_length(page: str) -> None:
    length = len((DOCS / page).read_text().splitlines())
    assert length <= limit(page), f"{page} is {length} lines, over {limit(page)}"


@pytest.mark.parametrize("page", pages())
def test_a_page_has_no_very_wide_line(page: str) -> None:
    wide = [line for _, line in prose(page) if len(line) > MAX_LINE]
    rows = [line for line in wide if line.lstrip().startswith("|")]
    assert len(wide) == len(rows), f"{page} has a line over {MAX_LINE} characters that is no row"
    # Pinned exactly, so a fixed row cannot come back unnoticed.
    assert len(rows) == WIDE_TABLE_ROWS.get(page, 0), f"{page} has {len(rows)} wide rows"


@pytest.mark.parametrize("page", pages())
def test_a_page_has_no_team_or_history_words(page: str) -> None:
    if page not in WORDS_EXEMPT:
        assert not words(page), f"{page} uses {sorted(words(page))}"
