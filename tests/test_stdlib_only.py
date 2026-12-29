"""Scrimmage loads into the customer's own program, so it imports only the standard library.

A third-party import there could clash with the versions the customer uses.
"""

import ast
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "packages" / "scrimmage" / "src" / "scrimmage"
# Python 3.14 added this module, so older versions do not list it.
STANDARD_LIBRARY = {*sys.stdlib_module_names, "annotationlib"}
# Commands that run in a process of their own, each with an optional extra to install.
SEPARATE_COMMANDS = {
    "mcp_server.py": {"anyio", "jsonschema", "mcp", "mcp_types"},
    "cert.py": {"cryptography"},
}
# Code the customer already has, loaded only when it is needed.
LOADED_FROM_THE_CUSTOMER = {
    "changes.py": {"importlib.import_module('brotli')", "importlib.import_module('brotlicffi')"},
    "mocks.py": {"importlib.import_module(module)"},
    "start.py": {"importlib.import_module(module)"},
}


def imported_names(path: Path) -> set[str]:
    """Every name a file imports, such as "json" or "scrimmage.cli"."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            names.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            code = ast.unparse(node)
            function = ast.unparse(node.func).split(".")[-1]
            if function not in ("import_module", "__import__"):
                continue
            if code in LOADED_FROM_THE_CUSTOMER.get(path.name, ()):
                continue
            match node.args:
                case [ast.Constant(value=str(name)), *_]:
                    names.add(name)
                case _:
                    names.add(f"unknown name in {code}")
    return names


def imported_roots(path: Path) -> set[str]:
    """The first part of each imported name, without imports relative to the package."""
    return {name.split(".")[0] for name in imported_names(path) if not name.startswith(".")}


def test_imports_only_the_standard_library() -> None:
    files = sorted(SOURCE.rglob("*.py"))
    assert files
    for path in files:
        allowed = STANDARD_LIBRARY | {"scrimmage"} | SEPARATE_COMMANDS.get(path.name, set())
        assert imported_roots(path) <= allowed, path.name


def test_nothing_imports_the_mcp_server() -> None:
    """It loads the MCP library, which must stay out of the customer's program."""
    for path in SOURCE.rglob("*.py"):
        for name in imported_names(path):
            assert "mcp_server" not in name.split("."), path.name


@pytest.mark.parametrize(
    "code",
    [
        "import scrimmage.mcp_server",
        "from scrimmage import cli, mcp_server as server",
        "from scrimmage.mcp_server import main",
        "from . import mcp_server",
        "from .mcp_server import main",
        "importlib.import_module('scrimmage.mcp_server')",
    ],
)
def test_every_way_to_import_a_module_is_seen(code: str, tmp_path: Path) -> None:
    file = tmp_path / "example.py"
    file.write_text(code)
    assert any("mcp_server" in name.split(".") for name in imported_names(file))
