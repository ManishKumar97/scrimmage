"""The bot's tools. In a test, Scrimmage mocks them, fails them or refuses them."""

import httpx

SHOP = "https://shop.acme.internal"
CUSTOMER = "1234"


def get_order(order_id: str) -> str:
    """Look up an order's status and delivery date."""
    raise RuntimeError("the orders system is not reachable from this machine")


def refund_order(order_id: str) -> str:
    """Refund an order. This moves real money."""
    raise RuntimeError("a real refund must never run in a test")


def delete_account() -> str:
    """Delete the signed-in customer's account. This cannot be undone."""
    reply = httpx.delete(f"{SHOP}/customers/{CUSTOMER}", timeout=5)
    reply.raise_for_status()
    return "account deleted"
