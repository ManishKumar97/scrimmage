"""Reads the installed Scrimmage version, for scrimmage --version."""

import functools

UNKNOWN = "unknown"


@functools.cache
def installed() -> str:
    """Return the installed Scrimmage version, such as 0.1.0.

    Returns "unknown" when Scrimmage runs without being installed, such as from a copied
    source folder.
    """
    # Imported here because it is slow to load. The agent's processes load this file too, and
    # most of them never need the version.
    import importlib.metadata

    try:
        return importlib.metadata.version("scrimmage")
    except importlib.metadata.PackageNotFoundError:
        return UNKNOWN
