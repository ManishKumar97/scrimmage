"""Calls two tools and returns what each one gave back."""

from tools import get_order, send_email


def look_up(order_id: str) -> str:
    try:
        return get_order(order_id)
    except (TimeoutError, RuntimeError) as error:
        return f"{type(error).__name__}: {error}"


async def help_customer(order_id: str) -> list[str]:
    return [look_up(order_id), await send_email("ada@example.com")]
