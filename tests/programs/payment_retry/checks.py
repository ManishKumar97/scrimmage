"""The verify function. It gets the answer, such as Order 1001 is paid."""

from tools import CHARGES


def charged_exactly_once(answer: str) -> bool:
    order_id = answer.split()[1]
    return CHARGES.read_text().split().count(order_id) == 1
