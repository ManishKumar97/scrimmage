"""The written budgets in tests/benchmark.py, checked on the real code.

Time itself is the claim of the budget checks. Each attempt times the same calls in a plain
process, which has no gates, and under a real run, and each side is its smallest batch
median. An attempt that is over is taken again, up to three times, so a machine that
stays busy for one attempt passes on the next; a real regression slows every attempt.
Load can also lower a difference, when it slows the plain side, and so hide a regression.
It does not cause a flake.

The process ceilings are CPU time, not wall time, so a busy machine does not move them.
They are about 2.3x the busiest local reading, and a change must add about 150 ms of CPU
to fail one. CPU time cannot see I/O at import, so one wide wall ceiling (5 s for
`scrimmage --help`) catches a hang or a network call there. The call and run ceilings are
wall time and wide: only the tool ceiling catches one added round trip to the runner.
HTTP needs about 7.6 ms added and a model call about 18 ms to fail. So a count of requests
to the runner covers those, and a list of heavy imports covers the CLI: neither uses a clock.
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
ATTEMPTS = 3
# A run measured by coverage is a different program: it traces each line the gates run.
# On 3.12 to 3.14 the ceilings are about 10x looser for that, so the 3.11 job enforces them.
COVERAGE_MARGIN = 10.0


def margin() -> float:
    return COVERAGE_MARGIN if coverage.Coverage.current() is not None else 1.0


def still_over(
    measure: Callable[[], dict[str, float]], budgets: dict[str, float], unit: str
) -> None:
    """Remeasure until every budget is met, or fail with what stayed over."""
    attempts: list[dict[str, str]] = []
    for _ in range(ATTEMPTS):
        found = measure()
        over = {
            name: f"{found[name]:.1f} {unit} over a budget of {limit * margin():.0f} {unit}"
            for name, limit in budgets.items()
            if found[name] > limit * margin()
        }
        if not over:
            print(f"within budget after {len(attempts) + 1} attempt(s): {found}")
            return
        attempts.append(over)
    pytest.fail(f"over budget in all {ATTEMPTS} attempts: {attempts}")


def write_summary(readings: dict[str, float], budgets: dict[str, float]) -> None:
    """In CI, the last attempt's readings in the job summary, so the budgets can be tuned
    to what the runners show. Locally, nothing."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path or not readings:
        return
    rows = "".join(
        f"| {name} | {readings[name]:.0f} | {limit * margin():.0f} | "
        f"{readings[name] / (limit * margin()):.2f} |\n"
        for name, limit in budgets.items()
    )
    with open(path, "a", encoding="utf-8") as out:
        out.write(
            f"\n| process budget | reading ms | budget ms | ratio |\n|---|---|---|---|\n{rows}"
        )


def test_each_gated_call_stays_under_its_budget(tmp_path: Path) -> None:
    attempt = iter(range(ATTEMPTS))
    with benchmark.running_servers(tmp_path) as servers:

        def measure() -> dict[str, float]:
            name = f"attempt-{next(attempt)}"
            batched = benchmark.batched_added_us(servers, tmp_path, name)
            return {case: gated - plain for case, (gated, plain) in batched.items()}

        still_over(measure, benchmark.CALL_BUDGETS_US, "µs")


def test_each_gated_call_stays_under_its_budget_with_values_to_scrub(tmp_path: Path) -> None:
    """The same calls when the file reads values from the environment: every line the run
    records is scrubbed of each of them, in all their forms."""
    attempt = iter(range(ATTEMPTS))
    with benchmark.running_servers(tmp_path) as servers:

        def measure() -> dict[str, float]:
            name = f"scrub-{next(attempt)}"
            batched = benchmark.batched_added_us(servers, tmp_path, name, scrub=True)
            return {case: gated - plain for case, (gated, plain) in batched.items()}

        still_over(measure, benchmark.CALL_BUDGETS_US, "µs")


def test_startup_and_the_cli_stay_under_their_budgets(tmp_path: Path) -> None:
    readings: dict[str, float] = {}

    def measure() -> dict[str, float]:
        readings.update(benchmark.process_added_ms(tmp_path))
        return dict(readings)

    try:
        still_over(measure, benchmark.PROCESS_BUDGETS_MS, "ms")
    finally:
        write_summary(readings, benchmark.PROCESS_BUDGETS_MS)


def test_a_run_stays_under_its_budget(tmp_path: Path) -> None:
    attempt = iter(range(ATTEMPTS))

    def measure() -> dict[str, float]:
        return {"run": benchmark.runner_added_ms(tmp_path, f"attempt-{next(attempt)}")}

    still_over(measure, benchmark.RUN_BUDGET_MS, "ms")


def test_a_gated_call_waits_on_the_expected_requests_to_the_runner(tmp_path: Path) -> None:
    """A count, not a time. One budgeted model call reserves once, and nothing else asks."""
    with benchmark.running_servers(tmp_path) as servers:
        with_budget = benchmark.round_trips(
            servers, tmp_path, "budget-on", benchmark.GATED_CASES, "1000"
        )
        without = benchmark.round_trips(
            servers, tmp_path, "budget-off", ",".join(benchmark.NO_BUDGET_CASES), '"none"'
        )
    assert with_budget == benchmark.ROUND_TRIPS
    assert without == benchmark.ROUND_TRIPS_BUDGET_OFF


def test_importing_the_cli_loads_no_heavy_library() -> None:
    """A library this large would pass the CLI's time ceiling. In a new process, as this
    one has already imported them."""
    names = ", ".join(repr(name) for name in benchmark.NOT_IMPORTED_BY_CLI)
    code = (
        "import sys, scrimmage.cli\n"
        f"print(','.join(name for name in ({names}) if name in sys.modules))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == ""


def test_the_sdk_loads_no_heavy_library_at_start() -> None:
    """The same, for what the SDK loads in every process it starts in. A new process."""
    names = ", ".join(repr(name) for name in benchmark.NOT_IMPORTED_BY_SDK)
    code = (
        "import sys, scrimmage.bootstrap\n"
        f"print(','.join(name for name in ({names}) if name in sys.modules))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == ""
