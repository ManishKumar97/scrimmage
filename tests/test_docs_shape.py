"""Every public docs page keeps to a length, a line width and a plain voice.

The lists below name the pages that break a rule today.
A page may not get worse than its entry, and an entry must go once its page is fixed,
so the lists only shrink.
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
    "install.md": 60,
    "quickstart.md": 150,
    "init.md": 150,
    "concepts.md": 120,
    "concepts/tests.md": 120,
    "concepts/calls.md": 120,
    "concepts/judging.md": 120,
    "concepts/budget.md": 100,
    "concepts/results.md": 100,
    "how-it-works.md": 150,
    "examples/index.md": 50,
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
    "safety.md": 400,
    "security.md": 450,
    "benchmarks.md": 200,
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
# The benchmark page reports the team's own runs, so it may speak as the team.
WORDS_EXEMPT = {"benchmarks.md"}

# Page -> its line count today.
ALLOWED_LONG_PAGES: dict[str, int] = {
    "index.md": 172,
    "install.md": 102,
    "quickstart.md": 232,
    "init.md": 194,
    "examples/anthropic-agent.md": 141,
    "examples/ci.md": 128,
    "examples/recording.md": 160,
    "examples/budget.md": 124,
    "examples/script-agent.md": 125,
    "examples/langgraph.md": 138,
    "examples/mcp.md": 151,
    "examples/service-agent.md": 126,
    "examples/unknown-tool.md": 385,
    "kubernetes.md": 796,
    "changing-results.md": 285,
    "guardrails.md": 352,
    "budget.md": 205,
    "prices.md": 234,
    "show.md": 219,
    "recording.md": 212,
    "limits/agents.md": 331,
    "limits/calls.md": 301,
    "safety.md": 610,
    "security.md": 751,
    "benchmarks.md": 214,
}
# Page -> how many lines over the width today.
ALLOWED_WIDE_LINES: dict[str, int] = {
    "index.md": 1,
    "init.md": 2,
    "examples/unknown-tool.md": 2,
    "web-requests.md": 2,
    "mcp.md": 1,
    "budget.md": 5,
    "prices.md": 1,
    "recording.md": 4,
    "how-it-works.md": 5,
    "limits.md": 3,
    "limits/agents.md": 7,
    "limits/calls.md": 7,
    "limits/model.md": 2,
    "limits/budget.md": 4,
    "limits/judging.md": 3,
    "safety.md": 18,
    "security.md": 22,
    "benchmarks.md": 2,
}
# Page -> the words it uses today.
ALLOWED_WORDS: dict[str, set[str]] = {
    "examples/anthropic-agent.md": {"release check"},
    "examples/ci.md": {"no longer"},
    "examples/recording.md": {"release check"},
    "examples/budget.md": {"release check"},
    "examples/mcp.md": {"our"},
    "examples/requests-write.md": {"before this release"},
    "examples/unknown-tool.md": {"no longer", "our", "we"},
    "docker.md": {"this repository tests"},
    "kubernetes.md": {"no longer", "the tests use", "this repository tests"},
    "guardrails.md": {"real-model check"},
    "budget.md": {"as before", "no longer"},
    "prices.md": {"no longer"},
    "recording.md": {"used to"},
    "ci.md": {"used to"},
    "limits/calls.md": {"as before", "used to"},
    "limits/model.md": {"no longer"},
}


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
    if page in ALLOWED_LONG_PAGES:
        assert length > limit(page), (
            f"{page} is {length} lines, within {limit(page)}: drop it from the list"
        )
        # An upper bound, not a pin: any edit to a long page changes its length.
        assert length <= ALLOWED_LONG_PAGES[page], f"{page} grew to {length} lines"
    else:
        assert length <= limit(page), f"{page} is {length} lines, over {limit(page)}"


@pytest.mark.parametrize("page", pages())
def test_a_page_has_no_very_wide_line(page: str) -> None:
    wide = sum(1 for _, line in prose(page) if len(line) > MAX_LINE)
    if page in ALLOWED_WIDE_LINES:
        # Pinned exactly, so a fixed line cannot come back unnoticed.
        assert wide == ALLOWED_WIDE_LINES[page], (
            f"{page} has {wide} lines over {MAX_LINE} characters, the list says"
            f" {ALLOWED_WIDE_LINES[page]}: set it to {wide}, or drop it at 0"
        )
    else:
        assert wide == 0, f"{page} has {wide} lines over {MAX_LINE} characters"


@pytest.mark.parametrize("page", pages())
def test_a_page_has_no_team_or_history_words(page: str) -> None:
    if page in WORDS_EXEMPT:
        return
    found = words(page)
    if page in ALLOWED_WORDS:
        # Pinned exactly, so a removed word cannot come back unnoticed.
        assert found == ALLOWED_WORDS[page], (
            f"{page} uses {sorted(found)}, the list says {sorted(ALLOWED_WORDS[page])}:"
            " set it to what the page uses, or drop it when clean"
        )
    else:
        assert not found, f"{page} uses {sorted(found)}"
