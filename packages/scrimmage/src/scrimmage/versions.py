"""Reads the installed Scrimmage version and compares it with another one.

scrimmage --version and the JSON output print it. When the agent runs inside a web service,
Scrimmage is installed there too, and both installs must be the same version.
"""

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


def same(sdk: object) -> bool:
    """True only for this process's own version, and only when it is known: `unknown`, from a
    Scrimmage with no package metadata, matches nothing, not even itself."""
    return sdk == installed() and sdk != UNKNOWN


def shown(text: object) -> str:
    """A version as a message may show it: printable characters only, and short."""
    return "".join(c for c in str(text) if c.isprintable())[:64]
