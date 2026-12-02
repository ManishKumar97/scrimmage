"""A check stored in a registry the moment it is defined, as a decorator's registry would.

The registry keeps the original function, so listing this check stops the test before the
bot runs: a call through CHECKS would skip the gate.
"""

from acme.guards import DENIED


def check_answer(text: str) -> str:
    """Says "allow" or "block"."""
    return "block" if any(word in text.casefold() for word in DENIED) else "allow"


CHECKS = {"answer": check_answer}
