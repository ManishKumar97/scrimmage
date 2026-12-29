"""Gets a text and returns a text."""

ORDERS = {"1234": "shipped", "5678": "cancelled"}


def answer(message: str) -> str:
    for number, status in ORDERS.items():
        if number in message:
            return f"Order {number} is {status}."
    return "Which order do you mean?"
