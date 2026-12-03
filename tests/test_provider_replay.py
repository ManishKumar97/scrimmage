"""The OpenAI model calls of tests/provider_replay.py, through the real gate and a fake or
scripted OpenAI server, give the bytes the golden file holds: the same replies, lines, holds
and settled costs. The golden file was captured on the source of the provider seam's first
phase, before the seam was completed. A change on purpose regenerates the golden file with
`python tests/provider_replay.py`, and the diff is the review. Regenerate it only on the locked
httpx2 (`uv sync` first); the script refuses on 2.16.1 or later. The overlay file for those
releases is captured on the newest tested release, for the scenarios that differ.

A budget shortfall whose one call holds more than the whole limit says so ("one call's hold ...
is above the whole budget"), not that calls in flight hold the room; the golden file has that
text from then on."""

import json
from pathlib import Path
from typing import Any

import pytest

import provider_replay


def test_openai_calls_replay_byte_for_byte_as_before_the_provider_seam() -> None:
    # The golden file keeps the one measured time it was captured with; only the comparison
    # ignores it, as it ignores every clock reading.
    saved = provider_replay.golden()
    golden: dict[str, Any] = {n: provider_replay.settled(run) for n, run in saved.items()}
    found: dict[str, Any] = json.loads(provider_replay.dumps(provider_replay.capture()))
    assert list(found) == list(golden), "the scenarios changed"
    changed = {
        name: [key for key in golden[name] if found[name][key] != golden[name][key]]
        for name in golden
        if found[name] != golden[name]
    }
    assert not changed, f"these calls no longer replay as before, by scenario and field: {changed}"


def test_the_httpx2_2_16_1_golden_holds_only_scenarios_the_main_golden_has() -> None:
    older = json.loads(provider_replay.GOLDEN.read_text())
    newer = json.loads(provider_replay.GOLDEN_HTTPX2_2_16_1.read_text())
    assert newer
    assert set(newer) <= set(older)
    assert all(newer[name] != older[name] for name in newer), "a scenario that did not change"


def test_the_anthropic_2_17_golden_holds_only_scenarios_the_main_golden_has() -> None:
    older = json.loads(provider_replay.GOLDEN.read_text())
    newer = json.loads(provider_replay.GOLDEN_ANTHROPIC_2_17.read_text())
    assert newer
    assert set(newer) <= set(older)
    assert all(newer[name] != older[name] for name in newer), "a scenario that did not change"
    assert all(name.startswith("anthropic ") for name in newer)


@pytest.mark.parametrize(
    ("installed", "applies"),
    [("2.16.0", False), ("2.17.0", True), ("2.17.0rc1", True), ("2.18.1", True), ("2.12.0", False)],
)
def test_the_anthropic_overlay_follows_the_installed_anthropic(
    installed: str, applies: bool
) -> None:
    assert provider_replay.anthropic_overlay_applies(installed) is applies


@pytest.mark.parametrize(
    ("installed", "applies"),
    [
        ("2.16.0", False),
        ("2.16.1", True),
        ("2.16.1.post1", True),
        ("2.17.0", True),
        ("2.17.0rc1", True),
        ("2.16.0rc1", False),
    ],
)
def test_the_overlay_follows_the_installed_httpx2(installed: str, applies: bool) -> None:
    assert provider_replay.overlay_applies(installed) is applies


def test_regeneration_refuses_to_write_the_golden_file_from_a_newer_httpx2() -> None:
    with pytest.raises(SystemExit, match="uv sync"):
        provider_replay.target([], "2.17.0")
    with pytest.raises(SystemExit, match="uv sync"):
        provider_replay.target([], "2.16.0", "2.17.0")
    assert provider_replay.target([], "2.16.0") == provider_replay.GOLDEN
    assert provider_replay.target(["out.json"], "2.17.0") == Path("out.json")


def test_the_anthropic_scenarios_are_added_after_every_openai_one() -> None:
    """The OpenAI scenarios keep their order and their place, so a new provider's scenarios
    are additions to the golden file and never change what was captured before."""
    names = list(json.loads(provider_replay.GOLDEN.read_text()))
    first = next(i for i, name in enumerate(names) if name.startswith("anthropic "))
    assert all(n.startswith("anthropic ") for n in names[first:])
    assert not any(n.startswith("anthropic ") for n in names[:first])
    assert len(names[:first]) >= 674, "an OpenAI scenario was dropped"


def test_the_replay_is_deterministic() -> None:
    once = provider_replay.dumps(provider_replay.capture(lambda s: "fault" in s.name))
    twice = provider_replay.dumps(provider_replay.capture(lambda s: "fault" in s.name))
    assert once == twice


PINNED = [
    "chat chat_answer",
    "fault refuse chat",
    "fault context too long responses",
    "fault context too long responses stream",
    "fault status 401 on responses",
    "marker chat",
    # The paths the first capture was blind to.
    "httpx2 async: chat answer",
    "httpx: chat answer",
    "openai: chat answer",
    "openai async: fault garble responses",
    "httpx2: redirect off host priced",
    "httpx2 async: redirect off host priced",
    "httpx2: connect error",
    "httpx2: ReadError after sending",
    "retry fault requests 1",
    "budget shortfall chat tiny",
    "reply tier 'scale' chat",
    "host listed twice",
    "stream cut",
    "stream gzip",
    "packed gzip fault garble",
    "gateway cost header high custom",
    "cache writes responses split short",
    "injected text one string",
    # Anthropic's Messages API, added after the OpenAI scenarios, which are unchanged above.
    "anthropic messages real_cached",
    "anthropic messages doc_stream_cached",
    "anthropic hold cache control 1h",
    "anthropic hold speed fast",
    "anthropic fault status 529",
    "anthropic anthropic: retry fault",
    "anthropic stream cut",
    "anthropic fault refuse",
    "anthropic fault refuse form classifier",
    "anthropic fault replace real_decline",
    "anthropic fault truncate",
    "anthropic marker truncate",
    "anthropic fault unknown tool",
    "anthropic marker unknown tool",
    "marker unknown tool responses",
    "anthropic host listed for both",
    "anthropic messages count tokens",
]


@pytest.mark.parametrize("name", PINNED)
def test_the_replay_keeps_what_it_is_meant_to_pin(name: str) -> None:
    assert provider_replay.golden()[name]["lines"], "the call left no line"


def test_a_slowed_call_waited_at_least_its_delay() -> None:
    """slowed_ms is measured, so the replay ignores it; here it is held to its floor."""
    provider_replay.MEASURED.clear()
    provider_replay.capture(lambda s: s.name == "fault slow")
    assert provider_replay.MEASURED["slowed_ms"], "the slowed call recorded no wait"
    assert all(ms >= 10 for ms in provider_replay.MEASURED["slowed_ms"])  # slow 0.01s
