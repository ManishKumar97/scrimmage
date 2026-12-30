"""The scrimmage command line. main reads what the user typed and runs one command."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from scrimmage import config, judge, runner, validate, versions
from scrimmage.errors import ConfigError

# The exit codes of the command.
STATUS_OK, STATUS_FAILED, STATUS_ERROR = 0, 1, 2


class PrintVersion(argparse.Action):
    """Print scrimmage and its version, then exit.

    argparse has its own version action, but that one needs the version for every command.
    This one reads it only when the user types --version.
    """

    def __init__(self, option_strings: Sequence[str], dest: str, **kwargs: object) -> None:
        super().__init__(option_strings, dest, nargs=0, help="print the version and exit")

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        del namespace, values, option_string  # the flag takes no value and sets nothing
        sys.stdout.write(f"scrimmage {versions.installed()}\n")
        parser.exit()


def main(argv: list[str] | None = None) -> int:
    """Run one scrimmage command and return its exit code.

    argv is the list of words after scrimmage, such as ["check", "shop.toml"]. None means argparse
    reads them from sys.argv, the list Python fills with what the user typed. Tests pass their
    own list, because their sys.argv holds the words that started pytest.
    """
    # Only full flag names. A short form such as --vers could stop working when a new flag is
    # added.
    parser = argparse.ArgumentParser(prog="scrimmage", allow_abbrev=False)
    parser.add_argument("--version", action=PrintVersion)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check",
        help="check scrimmage.toml for mistakes, without running any tests",
        allow_abbrev=False,
    )
    test = commands.add_parser("test", help="run every test in scrimmage.toml", allow_abbrev=False)
    for command in (check, test):
        command.add_argument(
            "path",
            nargs="?",
            default="scrimmage.toml",
            type=Path,
            help="path to the scrimmage.toml file, scrimmage.toml by default",
        )
    commands.add_parser(
        "schema", help="print the JSON Schema of scrimmage.toml", allow_abbrev=False
    )
    args = parser.parse_args(argv)
    if args.command == "schema":
        return run_schema()
    if args.command == "test":
        return run_test(args.path)
    return run_check(args.path)


def run_schema() -> int:
    """Print the JSON Schema of scrimmage.toml."""
    sys.stdout.write(validate.SCHEMA.read_text(encoding="utf-8"))
    return STATUS_OK


def read_config(path: Path) -> config.Config | None:
    """Read scrimmage.toml, or print its mistakes and return None."""
    try:
        return config.load(path.resolve())
    except ConfigError as exc:
        for problem in exc.problems:
            print(problem, file=sys.stderr)
        print(f"\nmistakes found: {len(exc.problems)}")
        return None


def run_check(path: Path) -> int:
    """Check scrimmage.toml, print the result and return the exit code."""
    found = read_config(path)
    if found is None:
        return STATUS_ERROR
    print(f"{path} is valid, tests: {len(found.tests)}")
    return STATUS_OK


def run_test(path: Path) -> int:
    """Run every test, print whether it passed and why not, and return the exit code."""
    found = read_config(path)
    if found is None:
        return STATUS_ERROR
    failed = 0
    for test in found.tests:
        run = runner.run_agent(found, test)
        failures = [] if run.error else judge.find_failures(test.expect, run)
        is_failed = bool(run.error or failures)
        failed += is_failed
        # flush, so that these lines stand after what the agent itself printed.
        print(f"{'FAIL' if is_failed else 'PASS'}  {test.name}", flush=True)
        if run.error:
            print(f"      Error: {run.error}", flush=True)
        for failure in failures:
            print(
                f"      {failure.where}: expected {failure.expected}, actual {failure.actual}",
                flush=True,
            )
    print(f"\n{len(found.tests) - failed} passed, {failed} failed")
    return STATUS_FAILED if failed else STATUS_OK
