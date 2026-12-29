"""No installed library is newer than the versions its gate was tested with.

This always passes with the versions in uv.lock.
A daily CI job installs the newest releases and fails here when one is past its range.
"""

import importlib.metadata

import pytest
from packaging.version import Version

import tested_ranges

RANGES = tested_ranges.ranges()


def test_the_main_gated_libraries_have_a_tested_range() -> None:
    libraries = {"httpx", "httpx2", "requests", "urllib3", "aiohttp", "langchain-core", "mcp"}
    assert libraries <= set(RANGES)


@pytest.mark.parametrize("library", RANGES)
def test_the_installed_library_is_not_newer_than_its_tested_range(library: str) -> None:
    installed = Version(importlib.metadata.version(library))
    _, newest_tested = RANGES[library]
    assert (installed.major, installed.minor) <= newest_tested, (
        "run the gate tests on this version, then widen TESTED in its gate"
    )
