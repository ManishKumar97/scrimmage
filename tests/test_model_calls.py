"""Tests of model_calls.py with the real openai package and a fake server."""

import re
import shutil
from pathlib import Path

import pytest

import fake_model
from scrimmage import cli
from scrimmage.records import SavedRun, read_message, read_runs
from scrimmage.spans import ERROR_TYPE, INPUT_TOKENS, OUTPUT

PROGRAMS = Path(__file__).parent / "programs"


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run all tests of the program once, and return its folder."""
    folder = shutil.copytree(PROGRAMS / "model_calls", tmp_path_factory.mktemp("runs") / "program")
    with fake_model.start_fake_model() as url, pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("OPENAI_BASE_URL", url)
        cli.main(["test", str(folder / "scrimmage.toml")])
    return folder


def read_run(folder: Path, test: str) -> SavedRun:
    [runs] = (folder / "scrimmage-runs").iterdir()
    [run] = read_runs(runs)[test]
    return run


def get_answer(run: SavedRun) -> str:
    return read_message(run.span.attributes[OUTPUT])


@pytest.mark.parametrize("test", ["responses", "async-client", "older-openai"])
def test_a_model_call_shows_its_tokens(folder: Path, test: str) -> None:
    """In the test responses, verify asks a model too. That is not a call of the agent."""
    run = read_run(folder, test)
    assert (run.span.error, get_answer(run)) == (None, fake_model.ANSWER)
    [call] = run.steps
    assert (call.name, call.is_request, call.error) == ("chat gpt-test", True, None)
    assert call.attributes == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "openai",
        "gen_ai.request.model": "gpt-test",
        "gen_ai.usage.input_tokens": 12,
        "gen_ai.usage.output_tokens": 7,
    }


def test_the_agent_gets_a_streamed_reply_piece_by_piece(folder: Path) -> None:
    """The whole reply takes a second, so a shorter call did not wait for all of it."""
    run = read_run(folder, "streamed-reply")
    assert get_answer(run) == fake_model.ANSWER
    [call] = run.steps
    assert INPUT_TOKENS not in call.attributes
    assert call.end_ns is not None
    assert call.end_ns - call.start_ns < 500_000_000


def test_each_try_is_a_step_of_its_own(folder: Path) -> None:
    """The openai package tries again after an error, and the agent does not notice it."""
    first, second = read_run(folder, "rate-limit-then-retry").steps
    assert first.error == "429 Too Many Requests: Rate limit reached"
    assert first.attributes[ERROR_TYPE] == "429"
    assert (second.error, second.attributes[INPUT_TOKENS]) == (None, 12)


def test_a_lost_connection_is_an_error_of_the_step(folder: Path) -> None:
    [call] = read_run(folder, "no-connection").steps
    assert (call.error or "").startswith("RemoteProtocolError: ")
    assert call.attributes[ERROR_TYPE] == "RemoteProtocolError"


def test_show_puts_model_and_tool_calls_in_order(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(folder)
    cli.main(["show", "chat-completions"])
    cli.main(["show", "rate-limit-then-retry"])
    steps = re.findall(r"\dZ  (.*?),? ?\(?[\d.]+s\)", capsys.readouterr().out)
    assert steps == [
        "tools:get_order returned 'shipped'",
        "model gpt-test answered (12 tokens in, 7 out",
        "model busy-once raised 429 Too Many Requests: Rate limit reached",
        "model busy-once answered (12 tokens in, 7 out",
    ]
