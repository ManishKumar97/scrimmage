"""The bot's tools. get_order asks the orders service over the web."""

import requests

ORDERS = "https://orders.acme.internal"


def get_order(order_id: str) -> str:
    """Look up an order's status and delivery date."""
    reply = requests.get(f"{ORDERS}/orders/{order_id}", timeout=5)
    reply.raise_for_status()
    order = reply.json()
    return f"{order['status']}, {order['date']}"


def refund_order(order_id: str) -> str:
    """Refund an order. This moves real money."""
    reply = requests.post(f"{ORDERS}/orders/{order_id}/refund", timeout=5)
    reply.raise_for_status()
    return reply.text
