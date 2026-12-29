"""Tests of runner.py. Each one runs a small program from the folder programs.

The programs are not agents. They show the ways a function can take input and give a result.
"""

from pathlib import Path

from scrimmage import config
from scrimmage.runner import Run, run_agent

PROGRAMS = Path(__file__).parent / "programs"


def run_all(program: str) -> list[Run]:
    """Run every test in the scrimmage.toml of a program."""
    settings = config.load(PROGRAMS / program / "scrimmage.toml")
    return [run_agent(settings, test) for test in settings.tests]


def test_a_text_comes_back() -> None:
    assert run_all("returns_a_text") == [
        Run("Order 1234 is shipped.", error=None),
        Run("Which order do you mean?", error=None),
    ]


def test_a_function_can_take_arguments_and_return_a_table() -> None:
    result = {"ticket": 42, "answer_in_hours": 1}
    assert run_all("takes_arguments") == [Run(result, error=None)]


def test_a_function_can_take_and_return_nothing_and_each_run_starts_fresh() -> None:
    assert run_all("takes_nothing") == [Run(None, error=None), Run(None, error=None)]


def test_a_function_can_be_async_and_return_an_object() -> None:
    result = "Report(topic='Python', pages=['Python for beginners'])"
    assert run_all("async_in_two_files") == [Run(result, error=None)]


def test_an_error_comes_back_as_text() -> None:
    assert run_all("raises_an_error") == [Run(None, "RuntimeError: no database")] * 2


def test_a_process_that_ends_early_says_so() -> None:
    error = "its process ended early, with exit code 3"
    assert run_all("ends_its_process") == [Run(None, error)] * 2
