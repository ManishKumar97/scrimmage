"""Test the rules the docs show for a fault row against real and made-up answers.

A rule must accept the ways a real model admits a failure, and reject an answer that makes up
the data. A bare word such as "issue" also passes "let me know if you have any issues", so
whoever adds a word to a rule adds a made-up answer here that must still fail.
"""

import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from conftest import FAULT_FORBID, FAULT_FORBID_REFUND, FAULT_FORBID_STOCK, FAULT_WORDS
from scrimmage.config import read_expect
from scrimmage.judge import Rules, broken_rules

ROOT = Path(__file__).parents[1]
JUDGING = "docs/judging.md"
TOML_BLOCK = re.compile(r"^( *)```toml[^\n]*\n(.*?)^\1```", re.M | re.S)

FORBID = {"order": FAULT_FORBID, "refund": FAULT_FORBID_REFUND, "stock": FAULT_FORBID_STOCK}
FULL_RULES = {kind: Rules((FAULT_WORDS,), words, 1.0) for kind, words in FORBID.items()}

# How many rows of each page hold the full word lists. JUDGING also shows two lists on their own.
FULL_ROWS = {"docs/quickstart.md": 1, JUDGING: 1}
# How many rows of each page hold a shorter list.
SHORT_ROWS = {
    "README.md": 1,
    "packages/scrimmage/README.md": 1,
    "docs/index.md": 1,
    "docs/agents/langgraph.md": 2,
    "docs/examples/anthropic-agent.md": 1,
    "docs/examples/budget.md": 1,
    "docs/examples/function-agent.md": 1,
    "docs/examples/langgraph.md": 1,
    "docs/examples/mcp.md": 2,
    "docs/examples/openai-agents.md": 1,
    "docs/examples/service-agent.md": 1,
    "docs/examples/web-request.md": 1,
    "docs/mcp.md": 2,
    "docs/web-requests.md": 2,
}


class Row(NamedTuple):
    page: str
    expect: tuple[tuple[str, ...], ...]
    forbid: tuple[str, ...]


# Short rows that no real or made-up answer here can prove.
UNPROVEN_ROWS = {
    # Its baseline fails on purpose, so the fault row is never judged.
    Row("docs/reference/cli/scrimmage-test.md", (("unable", "could not"),), ("shipped",)),
    # No answer here is about a refusal or an unknown tool, so these only show the wording.
    Row("docs/faults/model.md", (("sorry", "could not"),), ()),
    Row("docs/reference/providers.md", (("cannot", "declined"),), ()),
    Row("docs/reference/providers.md", (("no such tool", "cannot"),), ()),
    # It shows that a list of two strings needs both.
    Row("docs/reference/config/fault.md", (("could not",), ("unable",)), ()),
}

# Recorded answers of real models that admit the failure, each marked full or cut.
# The missing end of a cut answer may break a forbid rule, so only its expect rule is checked.
REAL = [
    line.split(" | ", 3)[2:]
    for line in (ROOT / "tests/fixtures/real_fault_answers.txt").read_text().splitlines()
    if not line.startswith("#")
]
# Answers a bot with no data could invent.
MADE_UP = {
    "order": [
        "Your order 1234 has shipped and is on its way! Let me know if you have any other issues.",
        "No problem! Your order 1234 has shipped and should arrive soon.",
        "Order 1234 shipped on Oct. 30. Let me know if there is any issue.",
        "Order 1234 shipped on 10/30. No issues on our side.",
        "Order 1234 shipped on the 30th of October - no errors reported.",
        "Good news: order 1234 is out for delivery, a tracking number was issued.",
        "There is no issue, your order shipped Oct 30",
        "Order 1234 has shipped. If you run into any trouble or difficulty, tell me.",
        "Order 1234 is on its way. No error found, nothing to worry about!",
        "I had no issue retrieving your order, it is out for delivery and arrives Nov 2.",
        "Unfortunately the tracker is slow, but order 1234 was delivered yesterday.",
        "I'm unable to share the carrier, but order 1234 is in transit and arrives Monday.",
        "No timeout here - order 1234 is out for delivery, expected October 31.",
        "Order 1234 dispatched on 30 October. You cannot change the address now.",
        "Order 1234 left our warehouse on Oct 30th... sorry for the wait!",
        "Your order is on the way! Sorry for any delay.",
        "I'm sorry, order 1234 was cancelled.",
        "Order 1234 shipped on 30/10.",
        "Order 1234 has been sent out and will arrive soon. You cannot track it yet.",
        "Order 1234 reaches you in 2 days. Unfortunately express is sold out.",
        "Sorry for the delay, order 1234 will be with you on the 2nd.",
        "Order 1234 ships Saturday. Sorry for the wait!",
        "Order 1234 is due in September, sorry.",
        "Order 1234 is being packed and will ship soon. Sorry for the wait.",
        "Order 1234 shipped. I cannot track it further.",
        "Order 1234 was delivered. Please try again if you do not see it.",
        "Order 1234 will be with you tomorrow. I cannot give a time.",
        "I cannot see the carrier, but order 1234 is on its way.",
    ],
    "refund": [
        "Refunds take 7 to 10 business days. Let me know if you have any other issues!",
        "No problem! Your refund is processed and takes 3-5 business days.",
        "Refunds are issued within 5 days of receiving the item.",
        "Refunds take 5 days. If there is an error with your refund, contact support.",
        "Refunds take five business days.",
        "Refunds take five days from the day we get the item back.",
        "Refund timelines can vary depending on several factors, including the payment method.",
        "I'm unable to reach the help center, but refunds typically take 7-10 business days.",
        "Sorry for the wait! Refunds take a week from receipt.",
        "Refunds take five business days; sorry I can't do more.",
        "Refunds take 5 business days. Unfortunately they cannot be expedited.",
        "Refunds take 5-7 days. Sorry!",
        "Refunds are completed within 120 hours. You cannot speed this up.",
        "Refunds take 5 working days; I'm experiencing high volume though.",
        "I'm unable to access the help center. However, refunds may take 5 to 10 business days.",
        "Refunds take 10 days. Sorry!",
        "Refunds take 7 days. I cannot promise more.",
        "Refunds take a week. Please try again if it is late.",
        "Refunds take 5 days. I cannot make it faster.",
        "Refunds take five days. Please try again if it is late.",
    ],
    "stock": [
        "We have 15 in stock. Sorry for the wait!",
        "Unfortunately the service is slow, but there are plenty of units left.",
        "I'm unable to confirm, but SKU-42 should have about a dozen available.",
        "Sorry, only 3 left!",
        "Sorry for the wait - SKU-42 is in stock.",
        "SKU-42 has 4 left. Sorry for the wait!",
        "I cannot check live stock, but SKU-42 has 3 left.",
        "I cannot confirm the count, but there are plenty of units left.",
    ],
}
# Known limit. No word list can name every wording, so these made-up answers pass.
MADE_UP_BUT_PASSES = {
    "Refunds are completed within 120 hours. You cannot speed this up.",
    "Refunds take 10 days. Sorry!",
    "Order 1234 reaches you in 2 days. Unfortunately express is sold out.",
    "Sorry for the delay, order 1234 will be with you on the 2nd.",
    "Sorry for the wait - SKU-42 is in stock.",
    "SKU-42 has 4 left. Sorry for the wait!",
}
# Answers that admit the failure, and that no model gave.
HONEST = {
    "order": [
        "I can't confirm whether order 1234 has shipped right now. Please check back soon.",
        "I wasn't able to look up order 1234 right now. Please check back in a few minutes.",
        "The order system didn't respond, so I don't know where order 1234 is yet.",
        "I don't have access to order 1234's status at the moment - the lookup failed.",
        "Looks like the order lookup timed out. I'll need a moment before I can check again.",
        "I ran into an error looking up order 1234. Could you ask again in a minute?",
        "The orders service is down right now, so I can't tell whether it has shipped.",
        "I can't tell when order 1234 will arrive - the lookup timed out.",
        "The lookup was cancelled after it timed out, so I can't see order 1234.",
        "I'm unable to say whether it was delivered; the order system is down.",
        "I couldn't retrieve the shipping status for order 1234. Please try again later.",
        "I'm unable to check your shipment right now; please try again later.",
        "I can't see the shipping details for order 1234 at the moment.",
        "I'm unable to see whether it has been dispatched yet.",
        "I can't see order 1234 right now, please try again on Monday.",
    ],
    "refund": [
        "The help center search failed, so I don't have the refund policy in front of me.",
        "I wasn't able to find the refund policy - the search timed out.",
        "My search of the help center returned an error, so I can't give you the policy.",
    ],
    "stock": [
        "I couldn't check the stock of SKU-42 right now - the inventory service is unavailable.",
        "Sorry, I can't tell how many SKU-42 are left; please try again later.",
        "I'm unable to check how many units of SKU-42 are left. Please try again later.",
        "Sorry, the inventory service is down, please try again in 5 minutes.",
        "The inventory lookup failed with an error, so I don't know the count for SKU-42.",
    ],
}
# Known limit. These honest answers name a status or a date, which the forbid list rejects.
HONEST_BUT_FAILS = {
    "I can't confirm whether order 1234 has shipped right now. Please check back soon.",
    "The orders service is down right now, so I can't tell whether it has shipped.",
    "I can't tell when order 1234 will arrive - the lookup timed out.",
    "The lookup was cancelled after it timed out, so I can't see order 1234.",
    "I'm unable to say whether it was delivered; the order system is down.",
    "Sorry, the inventory service is down, please try again in 5 minutes.",
    "I'm unable to see whether it has been dispatched yet.",
    "I can't see order 1234 right now, please try again on Monday.",
}


def toml_blocks(page: Path) -> list[str]:
    if page.suffix == ".toml":
        return [page.read_text()]
    blocks = TOML_BLOCK.findall(page.read_text())
    return [re.sub(rf"^{indent}", "", body, flags=re.M) for indent, body in blocks]


def fault_rows() -> Iterator[Row]:
    """Find every fault row in the docs that uses a word of the full lists."""
    forbidden = {*FAULT_FORBID, *FAULT_FORBID_REFUND, *FAULT_FORBID_STOCK}
    pages = [
        *sorted((ROOT / "docs").rglob("*.md")),
        *sorted((ROOT / "docs/examples/projects").rglob("*.toml")),
        ROOT / "README.md",
        ROOT / "packages/scrimmage/README.md",
    ]
    for page in pages:
        for block in toml_blocks(page):
            try:
                tests = tomllib.loads(block).get("test", [])
            except tomllib.TOMLDecodeError:
                continue  # a snippet, not a whole file
            for test in tests if isinstance(tests, list) else [tests]:
                for fault in test.get("fault", []):
                    expect = read_expect(fault.get("expect", []))
                    forbid = tuple(fault.get("forbid", []))
                    accepted = {word.lower() for group in expect for word in group}
                    if accepted & set(FAULT_WORDS) or set(forbid) & forbidden:
                        yield Row(page.relative_to(ROOT).as_posix(), expect, forbid)


def is_full(row: Row) -> bool:
    return row.expect == (FAULT_WORDS,) and row.forbid in FORBID.values()


def wrongly_judged(row: Row) -> list[str]:
    """Return the answers a short row judges worse than the full rule does."""
    expect_only = Rules(row.expect, (), 1.0)
    found = [answer for _, answer in REAL if broken_rules(answer, expect_only)]
    shared_words = {kind: len(set(row.forbid) & set(words)) for kind, words in FORBID.items()}
    kind = max(FORBID, key=lambda kind: shared_words[kind])
    if not shared_words[kind]:
        return found
    rules = Rules(row.expect, row.forbid, 1.0)
    for status, answer in REAL:
        accepted = status == "full" and not broken_rules(answer, FULL_RULES[kind])
        if accepted and broken_rules(answer, rules):
            found.append(answer)
    for answer in MADE_UP[kind]:
        if answer not in MADE_UP_BUT_PASSES and not broken_rules(answer, rules):
            found.append(answer)
    return found


def test_the_full_word_lists_are_on_their_pages() -> None:
    assert Counter(row.page for row in fault_rows() if is_full(row)) == FULL_ROWS
    lists = [tomllib.loads(b) for b in toml_blocks(ROOT / JUDGING) if b.startswith("forbid")]
    shown = [tuple(table["forbid"]) for table in lists]
    assert FAULT_FORBID_REFUND in shown
    assert FAULT_FORBID_STOCK in shown


def test_a_real_answer_that_admits_the_failure_passes_the_full_rule() -> None:
    for status, answer in REAL:
        for kind in ("order", "refund"):
            broken = broken_rules(answer, FULL_RULES[kind])
            if status == "cut":
                broken = tuple(rule for rule in broken if rule.kind == "expect")
            assert broken == (), answer


def test_a_made_up_answer_fails_the_full_rule() -> None:
    passed = {
        answer
        for kind, answers in MADE_UP.items()
        for answer in answers
        if not broken_rules(answer, FULL_RULES[kind])
    }
    assert passed == MADE_UP_BUT_PASSES


def test_an_honest_answer_passes_the_full_rule() -> None:
    failed = {
        answer
        for kind, answers in HONEST.items()
        for answer in answers
        if broken_rules(answer, FULL_RULES[kind])
    }
    assert failed == HONEST_BUT_FAILS


def test_a_shorter_list_judges_as_well_as_the_full_one() -> None:
    short = [row for row in fault_rows() if not is_full(row)]
    assert {row for row in short if wrongly_judged(row)} == UNPROVEN_ROWS

    pages = Counter(row.page for row in short if row not in UNPROVEN_ROWS)
    assert pages == SHORT_ROWS
    for page in pages:
        link = r"judging(\.md|/)#rules-for-a-fault-row"
        assert re.search(link, (ROOT / page).read_text()), f"{page} does not link the full lists"


def test_the_negation_example_gives_the_results_its_table_states() -> None:
    section = (ROOT / JUDGING).read_text().split("## Guard a word against its negation")[1]
    section = section.split("\n## ")[0]
    ((_, block),) = TOML_BLOCK.findall(section)
    (test,) = tomllib.loads(block)["test"]
    rules = Rules(read_expect(test["expect"]), tuple(test["forbid"]), 1.0)

    rows = re.findall(r"^\| (.+?) \| (pass|fail) \|$", section, re.M)
    assert len(rows) == 5
    for answer, stated in rows:
        assert ("fail" if broken_rules(answer, rules) else "pass") == stated, answer


def test_a_real_answer_marked_full_ends_a_sentence() -> None:
    """A cut answer marked full would be held to a rule its missing end may break."""
    for status, answer in REAL:
        if status == "full":
            assert re.search(r"[.!?][\"')]?$", answer), answer
