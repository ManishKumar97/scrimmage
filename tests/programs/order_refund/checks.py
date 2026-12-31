"""The verify function."""

from tools import execute


def refunded_once(answer: str) -> bool:
    return execute("SELECT order_id FROM refunds") == [("1234",)]
