"""The tools of program.py."""


def get_order(order_id: str) -> dict[str, str]:
    return {"id": order_id, "status": "shipped"}


async def send_email(to: str, text: str) -> str:
    return "sent"


def charge(order_id: str) -> None:
    raise ConnectionError("the bank is closed")


def not_named_in_the_test() -> None:
    pass
