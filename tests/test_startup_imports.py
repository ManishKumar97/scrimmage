"""The scrimmage command starts fast, as it loads and prepares only what every command needs."""

import json
import subprocess
import sys

import pytest

# Prints whether secrets was loaded, and how many results each cached function in redact holds.
IMPORT_THE_CLI = """
import json, sys
import scrimmage.cli
from scrimmage import redact

cached = {
    name: value.cache_info().currsize
    for name, value in vars(redact).items()
    if hasattr(value, "cache_info")
}
print(json.dumps(["secrets" in sys.modules, cached]))
"""


@pytest.mark.slow
def test_importing_the_cli_loads_no_secrets_and_compiles_no_redact_pattern() -> None:
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_THE_CLI], check=True, capture_output=True, text=True
    )
    secrets_loaded, cached = json.loads(result.stdout)
    assert not secrets_loaded
    assert cached, "redact has no cached function, so this test checks nothing"
    assert set(cached.values()) == {0}, cached
