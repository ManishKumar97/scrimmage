"""The setup functions. one_order uses a tool, which must not count as a call of the agent."""

from tools import create_order, execute


def create_tables() -> None:
    """The tables can be there already, from an earlier scrimmage test."""
    execute("CREATE TABLE IF NOT EXISTS orders (id TEXT)")
    execute("CREATE TABLE IF NOT EXISTS refunds (order_id TEXT)")


def no_orders() -> None:
    execute("DELETE FROM orders")
    execute("DELETE FROM refunds")


def one_order() -> None:
    no_orders()
    create_order("1234")
