"""Tools in packages installed with `pip install -e`, as teams install the code they work on."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

SCRIMMAGE = Path(__file__).parents[1] / "packages" / "scrimmage"
# The two build tools make different editable installs.
SETUPTOOLS_SHOP = """
[project]
name = "setuptools-shop"
version = "0.1"
[build-system]
requires = ["setuptools>=64"]
build-backend = "setuptools.build_meta"
[tool.setuptools]
packages = ["setuptools_shop"]
[tool.setuptools.package-dir]
setuptools_shop = "src/setuptools_shop"
"""
HATCH_SHOP = """
[project]
name = "hatch-shop"
version = "0.1"
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""
TOOLS = "def get_order(order_id):\n    return 'shipped'\n"
# When Python looks for eager_shop.tools, this imports eager_shop, so its code runs too early.
EAGER_FINDER = """
import importlib, sys
class EagerFinder:
    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name == "eager_shop.tools":
            importlib.import_module("eager_shop")
sys.meta_path.insert(0, EagerFinder)
"""
EAGER_MESSAGE = "EagerFinder imported eager_shop while Scrimmage looked up eager_shop.tools"


@pytest.fixture(scope="module")
def commands(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Install Scrimmage, the three shops and the eager finder. Return the folder of commands."""
    folder = tmp_path_factory.mktemp("editable")
    for name, settings in (("setuptools_shop", SETUPTOOLS_SHOP), ("hatch_shop", HATCH_SHOP)):
        package = folder / name / "src" / name
        package.mkdir(parents=True)
        (folder / name / "pyproject.toml").write_text(settings)
        # Importing the package before the agent does is an error.
        (package / "__init__.py").write_text("import sys\nassert 'bot' in sys.modules\n")
        (package / "tools.py").write_text(TOOLS)
    env = folder / "env"
    subprocess.run(["uv", "venv", "-p", sys.executable, env], check=True)
    command = ["uv", "pip", "install", "-p", env / "bin" / "python", "-e", SCRIMMAGE]
    command += ["-e", folder / "setuptools_shop", "-e", folder / "hatch_shop"]
    subprocess.run(command, check=True)
    [site_packages] = env.glob("lib/python*/site-packages")
    (site_packages / "eager_shop").mkdir()
    (site_packages / "eager_shop" / "__init__.py").touch()
    (site_packages / "eager_shop" / "tools.py").write_text(TOOLS)
    (site_packages / "eager_finder.py").write_text(EAGER_FINDER)
    (site_packages / "eager_finder.pth").write_text("import eager_finder\n")
    return env / "bin"


def run_agent(commands: Path, folder: Path, package: str) -> subprocess.CompletedProcess[str]:
    (folder / "bot.py").write_text(
        f"from {package} import tools\ndef answer(question):\n    return tools.get_order('1')\n"
    )
    (folder / "scrimmage.toml").write_text(f"""
[agent]
function = "bot:answer"
tools = ["{package}.tools:get_order"]
real = ["tool:get_order"]
runs = 1
max_cost_usd = "none"

[[test]]
name = "order"
question = "Where is order 1?"
expect = ["shipped"]
""")
    return subprocess.run(
        [commands / "scrimmage", "test"],
        cwd=folder,
        env={"PATH": f"{commands}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=120,
    )


def read_record(folder: Path) -> str:
    [record] = folder.glob("scrimmage-runs/*/run-*.jsonl")
    return record.read_text()


@pytest.mark.parametrize("package", ["setuptools_shop", "hatch_shop"])
def test_a_tool_in_an_editable_package_is_gated(
    package: str, commands: Path, tmp_path: Path
) -> None:
    result = run_agent(commands, tmp_path, package)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"call": "tool:get_order"' in read_record(tmp_path)


def test_a_package_that_is_imported_too_early_stops_the_run(commands: Path, tmp_path: Path) -> None:
    result = run_agent(commands, tmp_path, "eager_shop")
    assert result.returncode == 2, result.stdout + result.stderr
    assert EAGER_MESSAGE in result.stdout + result.stderr
    assert '"action": "real"' not in read_record(tmp_path)


def test_a_package_that_is_imported_too_early_stops_a_service(
    commands: Path, tmp_path: Path
) -> None:
    token = tmp_path / "token"
    token.write_text("a" * 64)
    token.chmod(0o600)
    result = subprocess.run(
        [
            commands / "python",
            "-c",
            "from scrimmage import bootstrap; bootstrap.start_service(); print('served')",
        ],
        cwd=tmp_path,
        env={
            "SCRIMMAGE_SERVICE": "1",
            "SCRIMMAGE_TOKEN_FILE": str(token),
            "SCRIMMAGE_CONTROL_URL": "http://127.0.0.1:1",
            "SCRIMMAGE_TOOLS": "eager_shop.tools:get_order",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert EAGER_MESSAGE in result.stderr
    assert result.stdout == ""
