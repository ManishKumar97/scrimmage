"""The check in conftest.py that fails a fast test when it starts a process.

Each test here runs pytest on a small test file of its own, with a copy of our conftest.py.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

TESTS = Path(__file__).parent
SETTINGS = f"""
[pytest]
pythonpath = {TESTS}
filterwarnings = error
markers =
    slow: starts a process
    needs_python(min, max, reason): a range
"""
CASES = """
import concurrent.futures
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

go, started = threading.Event(), threading.Event()


def start_process():
    subprocess.run(["true"], check=True)


def run_in_thread(function):
    thread = threading.Thread(target=function)
    thread.start()
    thread.join()


@pytest.fixture(scope="module")
def warm_pool():
    with ThreadPoolExecutor(1) as pool:
        pool.submit(len, "warm").result()  # Starts the pool's thread in the fixture.
        yield pool


@pytest.fixture(scope="module")
def lazy_pool():
    with ThreadPoolExecutor(1) as pool:
        yield pool  # The first test that uses the pool starts its thread.


def test_fails_direct_start():
    start_process()


def test_fails_start_in_own_thread():
    run_in_thread(start_process)


def test_fails_start_in_a_fixtures_pool(warm_pool):
    warm_pool.submit(start_process).result()


def test_passes_first_use_of_lazy_pool(lazy_pool):
    lazy_pool.submit(len, "warm").result()


def test_fails_start_in_lazy_pool(lazy_pool):
    lazy_pool.submit(start_process).result()


def test_fails_start_in_lazy_pool_from_own_thread(lazy_pool):
    run_in_thread(lambda: lazy_pool.submit(start_process).result())


@pytest.mark.needs_python(min=(3, 14), reason="InterpreterPoolExecutor is new in 3.14")
def test_passes_interpreter_pool():
    # The pool sends its task to another interpreter, so the check must not wrap the task.
    class OwnPool(concurrent.futures.InterpreterPoolExecutor):
        pass

    for pool_class in (concurrent.futures.InterpreterPoolExecutor, OwnPool):
        with pool_class(1) as pool:
            assert pool.submit(pow, 2, 3).result() == 8


@pytest.mark.slow
def test_passes_slow_start():
    start_process()


def test_passes_but_leaves_a_thread():
    def start_later():
        go.wait(30)
        start_process()
        started.set()

    threading.Thread(target=start_later, name="left-behind", daemon=True).start()


def test_passes_while_the_left_thread_starts_a_process():
    go.set()
    assert started.wait(30)
"""


def run_pytest(folder: Path, test_file: str, *options: str, ci: str = "") -> tuple[int, str]:
    """Run pytest on one test file with our conftest.py. Return its exit code and output."""
    shutil.copy(TESTS / "conftest.py", folder)
    (folder / "pytest.ini").write_text(SETTINGS)
    (folder / "test_cases.py").write_text(test_file)
    plugins_off = ["-p", "no:cacheprovider", "-p", "no:langsmith_plugin"]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *options, *plugins_off],
        cwd=folder,
        env={**os.environ, "CI": ci},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    return result.returncode, result.stdout


@pytest.mark.parametrize("options", [["-n", "0"], ["-n", "2", "--dist", "loadfile"]], ids=" ".join)
def test_a_fast_test_that_starts_a_process_fails(tmp_path: Path, options: list[str]) -> None:
    _, output = run_pytest(tmp_path, CASES, *options)

    failed = re.findall(r"^(?:ERROR|FAILED) test_cases.py::(\w+)", output, re.MULTILINE)
    assert sorted(failed) == sorted(re.findall(r"def (test_fails_\w+)", CASES)), output
    assert "starts a process (subprocess.Popen in thread 'MainThread'), so mark it slow" in output

    # A start by a thread that an earlier test left running is reported and fails no test.
    assert re.search(
        r"^1 stray process start\(s\): subprocess.Popen from thread 'left-behind' \(ident \d+\), "
        r"left running by test_cases.py::test_passes_but_leaves_a_thread "
        r"during test_cases.py::test_passes_while_the_left_thread_starts_a_process$",
        output,
        re.MULTILINE,
    ), output


@pytest.mark.parametrize(("ci", "exit_code"), [("1", 1), ("", 5)], ids=["in CI", "not in CI"])
def test_a_skipped_test_file_fails_the_run_only_in_ci(
    tmp_path: Path, ci: str, exit_code: int
) -> None:
    skipped = 'import pytest\npytest.skip("no module", allow_module_level=True)\n'
    result = run_pytest(tmp_path, skipped, "-n", "0", ci=ci)
    # Pytest itself exits with 5 when it finds no tests.
    assert result[0] == exit_code, result[1]
    assert ("skipped tests are not allowed in CI" in result[1]) == bool(ci)
    assert "INTERNALERROR" not in result[1]
