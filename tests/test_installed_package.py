"""Tests of Scrimmage as a customer installs it, not as it sits in this repository."""

import importlib.metadata
import os
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from fakes.openai_server import FakeOpenAI

pytestmark = pytest.mark.slow

VERSION = importlib.metadata.version("scrimmage")
OLDEST_PYTHON, NEWEST_PYTHON = "3.11", "3.14"
# Keeps this machine's settings, such as API keys, out of the tests. PATH is needed to find uv.
CLEAN_ENV = {"PATH": os.environ["PATH"]}


def run_process(
    command: list[str | Path], cwd: Path, env: dict[str, str] = CLEAN_ENV
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=600)


def install_scrimmage(package_file: Path, folder: Path, python: str = OLDEST_PYTHON) -> Path:
    """Install Scrimmage into a new environment and return the folder that holds its commands."""
    subprocess.run(["uv", "venv", "-p", python, folder], env=CLEAN_ENV, check=True)
    commands = folder / "bin"
    subprocess.run(
        ["uv", "pip", "install", "-p", commands / "python", "--no-index", package_file],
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


def test_all_three_commands_start(package_file: Path, tmp_path: Path) -> None:
    commands = install_scrimmage(package_file, tmp_path / "env")

    result = run_process([commands / "scrimmage", "--version"], tmp_path)
    assert result.returncode == 0
    assert result.stdout == f"scrimmage {VERSION}\n"

    result = run_process([commands / "scrimmage-run", "--help"], tmp_path)
    assert result.returncode == 0
    assert result.stdout.startswith("usage: scrimmage-run")

    # Without its optional extra, scrimmage-mcp says how to install it.
    result = run_process([commands / "scrimmage-mcp"], tmp_path)
    assert result.returncode == 2
    assert 'pip install "scrimmage[mcp]"' in result.stderr


@pytest.mark.parametrize("python_version", [OLDEST_PYTHON, NEWEST_PYTHON])
def test_a_customer_can_follow_the_quickstart(
    python_version: str, package_file: Path, tmp_path: Path, fake_openai: Callable[..., FakeOpenAI]
) -> None:
    commands = install_scrimmage(package_file, tmp_path / "env", python_version)
    result = run_process(["uv", "pip", "install", "-p", commands / "python", "openai"], tmp_path)
    assert result.returncode == 0

    result = run_process([commands / "scrimmage", "init", "--example", "order-bot"], tmp_path)
    assert result.returncode == 0

    # Allow the local fake model that stands in for OpenAI.
    settings = tmp_path / "order-bot" / "scrimmage.toml"
    allowed = '[agent]\nmodel_hosts = [{host = "127.0.0.1", provider = "openai"}]\n'
    settings.write_text(settings.read_text().replace("[agent]\n", allowed))
    model = fake_openai(["acme_get_order", "acme_answer|acme_admits"])
    env = {**CLEAN_ENV, "OPENAI_BASE_URL": model.base_url, "OPENAI_API_KEY": "test"}

    result = run_process([commands / "scrimmage", "test"], settings.parent, env)
    assert result.returncode == 0
    assert "2 rows" in result.stdout


def test_importing_scrimmage_loads_nothing_else(package_file: Path, tmp_path: Path) -> None:
    """Production code may import scrimmage, so the import must start nothing."""
    commands = install_scrimmage(package_file, tmp_path / "env")
    code = (
        "import sys; before = set(sys.modules); import scrimmage; print(set(sys.modules) - before)"
    )
    result = run_process([commands / "python", "-c", code], tmp_path)
    assert result.stdout == "{'scrimmage'}\n"
