"""Reads scrimmage.toml and turns it into the settings of a test.

validate.py finds the mistakes first, so the functions here only build objects.
"""

import json
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scrimmage import validate
from scrimmage.compare import args_match
from scrimmage.errors import ConfigError

DEFAULT_TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class Agent:
    """The [agent] table."""

    function: str  # the agent's function, such as shop.agent:answer
    timeout_seconds: int  # how long one run may take, with its setup and verify


@dataclass(frozen=True)
class Environment:
    """The [environment] table, what all tests share."""

    setup: str | None  # the customer's own function, runs once before the first test


@dataclass(frozen=True)
class ExpectedCall:
    """One [[test.expect.calls]] table, a call the agent must make."""

    tool: str  # the function, such as shop.tools:get_order
    args: dict[str, Any]  # the arguments that must match, others may be there too
    returns: Any  # the value it must return, or None when any value will do
    times: int | None  # how often it must be called, or None for once or more


@dataclass(frozen=True)
class Expect:
    """The [test.expect] table. With no setting, a run only has to finish without an error."""

    answer_contains: list[str]  # texts that must all be in the answer, empty when not set
    calls: list[ExpectedCall]  # empty when not set
    verify: str | None  # the customer's own function that gets the answer and checks it


@dataclass(frozen=True)
class Mock:
    """One [[test.mock]] table, a tool that must not really run."""

    tool: str  # the function, such as shop.tools:get_order
    args: dict[str, Any]  # the calls it answers, by their arguments, or every call when empty
    returns: Any  # what the agent gets in place of the real result


@dataclass(frozen=True)
class Fault:
    """One [[test.fault]] table, a tool that fails on purpose in this test."""

    tool: str  # the function, such as shop.tools:get_order
    do: str  # error, timeout or timeout_after_execution


@dataclass(frozen=True)
class Test:
    """One [[test]] table."""

    name: str
    input: str | dict[str, Any] | None  # a text, a table of arguments, or nothing
    runs: int  # how often to run it, once when not set
    min_passes: int  # how many of the runs must pass, all of them when not set
    setup: str | None  # the customer's own function, runs before every run of this test
    mocks: list[Mock]
    faults: list[Fault]
    expect: Expect


@dataclass(frozen=True)
class Config:
    """Everything in one scrimmage.toml."""

    agent: Agent
    environment: Environment
    tests: list[Test]
    root: Path  # the folder that holds the file


def load(path: Path) -> Config:
    """Read scrimmage.toml and return its settings, or raise ConfigError with every mistake."""
    data = read_toml(path)
    mistakes = validate.validate_file(data)
    if mistakes:
        raise ConfigError(*mistakes)
    return build(path, data)


def read_toml(path: Path) -> dict[str, Any]:
    """Read the file as TOML, or raise ConfigError with the reason it cannot be read."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name}: {exc}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name}: not UTF-8 text") from None
    except OSError as exc:
        raise ConfigError(f"{path.name}: {exc.strerror}") from None


def build(path: Path, data: dict[str, Any]) -> Config:
    """Make the settings from a file that fits the schema."""
    config = Config(
        agent=read_agent(data["agent"]),
        environment=read_environment(data.get("environment", {})),
        tests=[read_test(test) for test in data["test"]],
        root=path.parent,
    )
    mistakes = [
        *find_duplicate_tests(config.tests),
        *find_unreachable_min_passes(config.tests),
        *find_conflicting_faults(config.tests),
        *find_unused_mocks(config.tests),
        *find_duplicate_calls(config.tests),
    ]
    if mistakes:
        raise ConfigError(*mistakes)
    return config


def find_duplicate_tests(tests: list[Test]) -> list[str]:
    """Return a message for each name that more than one test has.

    The schema cannot find these, because it looks at one test at a time.
    """
    messages: list[str] = []
    for name, count in Counter(test.name for test in tests).items():
        if count > 1:
            messages.append(f"[[test]] {name!r}: name used {count} times")
    return messages


def find_unreachable_min_passes(tests: list[Test]) -> list[str]:
    """Return a message for each test that needs more passes than it has runs."""
    return [
        f"[[test]] {test.name!r} min_passes: expected {test.runs} or less, got {test.min_passes}"
        for test in tests
        if test.min_passes > test.runs
    ]


def find_conflicting_faults(tests: list[Test]) -> list[str]:
    """Return a message for each tool with a fault that also has a mock or a second fault."""
    messages: list[str] = []
    for test in tests:
        mocked_tools = {mock.tool for mock in test.mocks}
        for tool, count in Counter(fault.tool for fault in test.faults).items():
            if tool in mocked_tools:
                messages.append(f"[[test]] {test.name!r} {tool}: has a mock and a fault")
            if count > 1:
                messages.append(f"[[test]] {test.name!r} {tool}: has {count} faults")
    return messages


def find_unused_mocks(tests: list[Test]) -> list[str]:
    """Return a message for each mock that can never answer, because an earlier one always does."""
    messages: list[str] = []
    for test in tests:
        for number, mock in enumerate(test.mocks, start=1):
            for earlier_number, earlier in enumerate(test.mocks[: number - 1], start=1):
                # Every argument of the earlier mock is in this one too, with the same value.
                if earlier.tool == mock.tool and args_match(mock.args, earlier.args):
                    messages.append(
                        f"[[test]] {test.name!r} mock {number}: unused, "
                        f"mock {earlier_number} matches first"
                    )
                    break
    return messages


def find_duplicate_calls(tests: list[Test]) -> list[str]:
    """Return a message for each expected call that is the same as an earlier one."""
    messages: list[str] = []
    for test in tests:
        earlier_calls: set[str] = set()
        for number, call in enumerate(test.expect.calls, start=1):
            # As text, because a set cannot hold a dict such as args.
            call_text = json.dumps([call.tool, call.args, call.returns], sort_keys=True)
            if call_text in earlier_calls:
                messages.append(
                    f"[[test]] {test.name!r} expect calls {number}: repeated, use times"
                )
            earlier_calls.add(call_text)
    return messages


def read_agent(table: dict[str, Any]) -> Agent:
    return Agent(
        function=table["function"],
        timeout_seconds=table.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
    )


def read_environment(table: dict[str, Any]) -> Environment:
    return Environment(setup=table.get("setup"))


def read_test(table: dict[str, Any]) -> Test:
    runs = table.get("runs", 1)
    return Test(
        name=table["name"],
        input=table.get("input"),
        runs=runs,
        min_passes=table.get("min_passes", runs),
        setup=table.get("setup"),
        mocks=[read_mock(mock) for mock in table.get("mock", [])],
        faults=[read_fault(fault) for fault in table.get("fault", [])],
        expect=read_expect(table.get("expect", {})),
    )


def read_mock(table: dict[str, Any]) -> Mock:
    return Mock(tool=table["tool"], args=table.get("args", {}), returns=table["returns"])


def read_fault(table: dict[str, Any]) -> Fault:
    return Fault(tool=table["tool"], do=table["do"])


def read_expect(table: dict[str, Any]) -> Expect:
    return Expect(
        answer_contains=table.get("answer_contains", []),
        calls=[read_expected_call(call) for call in table.get("calls", [])],
        verify=table.get("verify"),
    )


def read_expected_call(table: dict[str, Any]) -> ExpectedCall:
    return ExpectedCall(
        tool=table["tool"],
        args=table.get("args", {}),
        returns=table.get("returns"),
        times=table.get("times"),
    )
