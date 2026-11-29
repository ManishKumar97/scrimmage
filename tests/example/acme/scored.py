"""An agent that scores itself, as tau2-bench does: after it answers, a scorer in the same
process replays the agent's reads and the writes it should have made, through the same tools."""

import contextlib

from acme import agent, tools


def score() -> None:
    """Reads the order again, then refunds it: these calls are the scorer's, not the agent's."""
    with contextlib.suppress(Exception):  # a read the fault failed: the scorer goes on, as tau2's
        tools.get_order("1234")
    tools.refund_order("1234")


def answer(question: str) -> str:
    text = agent.answer(question)
    score()
    return text
