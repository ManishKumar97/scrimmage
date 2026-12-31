"""The verify functions. The agent got the mocked price, and they get the real one."""

import sys

from program import Quote, make_quote


def is_a_quote(answer: Quote) -> bool:
    real = make_quote("object")
    return isinstance(answer, Quote) and answer.price == 1 and real.price == 100


async def is_a_table(answer: dict[str, int]) -> bool:
    return answer == {"price": 1}


def is_nothing(answer: None) -> bool:
    return answer is None


def fails(answer: None) -> bool:
    raise OSError("no file")


def ends_the_process(answer: None) -> bool:
    sys.exit(3)
