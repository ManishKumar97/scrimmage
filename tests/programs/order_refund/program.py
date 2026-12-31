"""Refunds an order that is in the database."""

import tools


def refund_order(order_id: str) -> str:
    if not tools.order_exists(order_id):
        return f"Order {order_id} was not found."
    tools.create_refund(order_id)
    return f"Order {order_id} is refunded."
