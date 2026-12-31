"""Returns the price as an object, as a table or not at all."""

import threading
from typing import Any

from tools import get_price  # its own copy of the name


class Quote:
    """Holds a lock, so it can never be saved to a file or sent to another process."""

    def __init__(self, price: int) -> None:
        self.price = price
        self.lock = threading.Lock()


def make_quote(shape: str) -> Any:
    price = get_price()
    if shape == "object":
        return Quote(price)
    if shape == "table":
        return {"price": price}
    return None
