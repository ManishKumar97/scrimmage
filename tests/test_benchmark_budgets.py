"""What Scrimmage may cost, measured on the real code by tests/benchmark.py.

The budgets and the reason for each one are in that file.
"""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import coverage
import pytest

import benchmark

pytestmark = pytest.mark.slow
# Coverage traces every line, which makes the measured code about 10 times slower.
MARGIN = 10 if coverage.Coverage.current() else 1

Readings = dict[str, float]


def measure_until_within(
    budgets: Readings, measure: Callable[[str], Readings]
) -> tuple[Readings, Readings]:
    """Return the last readings and those over budget. A busy machine gets three attempts."""
    readings: Readings = {}
    over: Readings = {}
    for attempt in ("first", "second", "third"):
        readings = measure(attempt)
        over = {name: readings[name] for name in budgets if readings[name] > budgets[name] * MARGIN}
        print(f"{attempt} attempt, over budget: {over}, budgets: {budgets}, margin: {MARGIN}")
        if not over:
            break
    return readings, over


@pytest.mark.parametrize("scrub", [False, True], ids=["no secrets", "secrets to remove"])
def test_each_gated_call_stays_under_its_budget(scrub: bool, tmp_path: Path) -> None:
    with benchmark.running_servers(tmp_path) as servers:

        def measure(attempt: str) -> Readings:
            times = benchmark.batched_added_us(servers, tmp_path, attempt, scrub=scrub)
            return {call: gated - plain for call, (gated, plain) in times.items()}

        _, over = measure_until_within(benchmark.CALL_BUDGETS_US, measure)
    assert not over


def test_startup_and_the_cli_stay_under_their_budgets(tmp_path: Path) -> None:
    budgets = benchmark.PROCESS_BUDGETS_MS
    readings, over = measure_until_within(
        budgets, lambda _attempt: benchmark.process_added_ms(tmp_path)
    )
    # Shown on the page of the CI job, to tune the budgets with.
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write("\n| process budget | reading ms | budget ms |\n|---|---|---|\n")
            for name, budget in budgets.items():
                summary.write(f"| {name} | {readings[name]:.0f} | {budget * MARGIN:.0f} |\n")
    assert not over


def test_a_run_stays_under_its_budget(tmp_path: Path) -> None:
    _, over = measure_until_within(
        benchmark.RUN_BUDGET_MS,
        lambda attempt: {"run": benchmark.runner_added_ms(tmp_path, attempt)},
    )
    assert not over


def test_a_gated_call_waits_on_the_expected_requests_to_the_runner(tmp_path: Path) -> None:
    """Only a model call with a budget asks the runner, once, to reserve its cost."""
    calls_without_budget = ",".join(benchmark.NO_BUDGET_CASES)
    with benchmark.running_servers(tmp_path) as servers:
        with_budget = benchmark.round_trips(
            servers, tmp_path, "budget-on", benchmark.GATED_CASES, "1000"
        )
        without_budget = benchmark.round_trips(
            servers, tmp_path, "budget-off", calls_without_budget, '"none"'
        )
    assert with_budget == benchmark.ROUND_TRIPS
    assert without_budget == benchmark.ROUND_TRIPS_BUDGET_OFF


@pytest.mark.parametrize(
    ("module", "heavy"),
    [
        pytest.param("scrimmage.cli", benchmark.NOT_IMPORTED_BY_CLI, id="command line"),
        pytest.param("scrimmage.bootstrap", benchmark.NOT_IMPORTED_BY_SDK, id="agent start"),
    ],
)
def test_no_heavy_library_is_imported_at_start(module: str, heavy: tuple[str, ...]) -> None:
    code = f"import sys, {module}; print([name for name in {heavy} if name in sys.modules])"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.stdout == "[]\n", result.stderr
