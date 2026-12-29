"""Model calls through the real gate still give what the saved file holds.

The saved file has the reply, the record lines and the cost of hundreds of calls to a fake
provider. After a change on purpose, provider_replay.py writes a new file to review."""

import json
from pathlib import Path
from typing import Any

import pytest

import provider_replay


def is_anthropic(scenario: str) -> bool:
    return scenario.startswith("anthropic ")


def test_every_call_gives_what_the_saved_file_holds() -> None:
    saved: dict[str, Any] = {
        name: provider_replay.settled(run) for name, run in provider_replay.golden().items()
    }
    replayed = json.loads(provider_replay.dumps(provider_replay.capture()))
    assert list(replayed) == list(saved)
    changed = {
        name: [field for field in run if replayed[name][field] != run[field]]
        for name, run in saved.items()
        if replayed[name] != run
    }
    assert changed == {}


def test_no_scenario_was_dropped_from_the_saved_file() -> None:
    saved = json.loads(provider_replay.GOLDEN.read_text())
    openai = [name for name in saved if not is_anthropic(name)]
    assert len(openai) >= 681
    assert len(saved) - len(openai) >= 194
    # Anthropic comes last, so adding a scenario never moves an OpenAI one.
    assert list(saved)[: len(openai)] == openai
    assert [name for name, run in saved.items() if not run["lines"]] == []


@pytest.mark.parametrize(
    "newer_file", [provider_replay.GOLDEN_HTTPX2_2_16_1, provider_replay.GOLDEN_ANTHROPIC_2_17]
)
def test_the_file_for_a_newer_library_holds_only_what_that_library_changed(
    newer_file: Path,
) -> None:
    saved = json.loads(provider_replay.GOLDEN.read_text())
    newer = json.loads(newer_file.read_text())
    assert newer
    for name, run in newer.items():
        assert run != saved[name]
        assert is_anthropic(name) == (newer_file == provider_replay.GOLDEN_ANTHROPIC_2_17)


def test_the_installed_versions_pick_the_saved_files() -> None:
    assert not provider_replay.overlay_applies("2.16.0")
    assert provider_replay.overlay_applies("2.16.1")
    assert provider_replay.overlay_applies("2.17.0rc1")
    assert not provider_replay.anthropic_overlay_applies("2.16.0")
    assert provider_replay.anthropic_overlay_applies("2.17.0")
    assert provider_replay.anthropic_overlay_applies("2.17.0rc1")


def test_the_saved_file_is_not_overwritten_from_a_newer_library() -> None:
    with pytest.raises(SystemExit, match="uv sync"):
        provider_replay.target([], "2.17.0", "2.16.0")
    with pytest.raises(SystemExit, match="uv sync"):
        provider_replay.target([], "2.16.0", "2.17.0")
    assert provider_replay.target([], "2.16.0", "2.16.0") == provider_replay.GOLDEN
    assert provider_replay.target(["out.json"], "2.17.0") == Path("out.json")


def test_a_slowed_call_waited_at_least_its_delay() -> None:
    """The saved file leaves out measured times, so the 0.01 second delay is checked here."""
    provider_replay.MEASURED.clear()
    provider_replay.capture(lambda scenario: scenario.name == "fault slow")
    waits = provider_replay.MEASURED["slowed_ms"]
    assert waits
    assert min(waits) >= 10
