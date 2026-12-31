"""Calls tools in different ways. One tool fails, and one is not named in scrimmage.toml."""

import tools
from tools import get_order


async def help_customer(order_id: str) -> str:
    order = get_order(order_id)
    tools.not_named_in_the_test()
    try:
        tools.charge(order_id=order_id)
    except ConnectionError:
        await tools.send_email("ada@example.com", text="We could not charge you.")
    return order["status"]
