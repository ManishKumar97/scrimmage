"""Tests of Scrimmage as a customer installs it, not as it sits in this repository."""

import importlib.metadata
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

PROGRAMS = Path(__file__).parent / "programs"
VERSION = importlib.metadata.version("scrimmage")
OLDEST_PYTHON = "3.11"
# Keeps this machine's settings, such as API keys, out of the tests. PATH is needed to find uv.
CLEAN_ENV = {"PATH": os.environ["PATH"]}


def run_process(
    command: list[str | Path], cwd: Path, env: dict[str, str] = CLEAN_ENV
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=600)


def install_scrimmage(package_file: Path, folder: Path, *others: str) -> Path:
    """Install Scrimmage into a new environment and return the folder that holds its commands."""
    subprocess.run(["uv", "venv", "-p", OLDEST_PYTHON, folder], env=CLEAN_ENV, check=True)
    commands = folder / "bin"
    subprocess.run(
        ["uv", "pip", "install", "-p", commands / "python", package_file, *others],
        env=CLEAN_ENV,
        check=True,
    )
    return commands


@pytest.fixture(scope="module")
def package_file(tmp_path_factory: pytest.TempPathFactory, pytestconfig: pytest.Config) -> Path:
    """Build Scrimmage once for this file and return the .whl file that pip installs."""
    out = tmp_path_factory.mktemp("dist")
    subprocess.run(
        ["uv", "build", "--package", "scrimmage", "-o", out],
        cwd=pytestconfig.rootpath,
        env=CLEAN_ENV,
        check=True,
    )
    return next(out.glob("*.whl"))


def test_the_package_holds_only_scrimmage(package_file: Path) -> None:
    with zipfile.ZipFile(package_file) as archive:
        folders = {name.split("/")[0] for name in archive.namelist()}
    assert folders == {"scrimmage", f"scrimmage-{VERSION}.dist-info"}


def test_the_command_starts(package_file: Path, tmp_path: Path) -> None:
    commands = install_scrimmage(package_file, tmp_path / "env")

    result = run_process([commands / "scrimmage", "--version"], tmp_path)
    assert result.returncode == 0
    assert result.stdout == f"scrimmage {VERSION}\n"


def test_importing_scrimmage_loads_nothing_else(package_file: Path, tmp_path: Path) -> None:
    """Production code may import scrimmage, so the import must start nothing."""
    commands = install_scrimmage(package_file, tmp_path / "env")
    code = (
        "import sys; before = set(sys.modules); import scrimmage; print(set(sys.modules) - before)"
    )
    result = run_process([commands / "python", "-c", code], tmp_path)
    assert result.stdout == "{'scrimmage'}\n"


@pytest.mark.parametrize("version", ["==1.20.0", "==1.30.0", ""])
def test_a_test_runs_with_the_opentelemetry_of_the_customer(
    version: str, package_file: Path, tmp_path: Path
) -> None:
    """Scrimmage must work with the version that is there, from the oldest to the newest."""
    commands = install_scrimmage(package_file, tmp_path / "env", f"opentelemetry-sdk{version}")
    program = shutil.copytree(PROGRAMS / "trace_id", tmp_path / "program")
    result = run_process([commands / "scrimmage", "test"], program)
    assert "2 passed, 0 failed" in result.stdout, result.stdout
    shown = run_process([commands / "scrimmage", "show", "trace-id-first-run"], program)
    assert "tools:get_order returned 'shipped'" in shown.stdout
