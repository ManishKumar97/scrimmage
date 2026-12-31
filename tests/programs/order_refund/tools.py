"""The tools of program.py. They use a SQLite database."""

import sqlite3
from contextlib import closing
from typing import Any


def execute(sql: str, *values: str) -> list[Any]:
    with closing(sqlite3.connect("shop.db")) as database, database:
        return database.execute(sql, values).fetchall()


def create_order(order_id: str) -> None:
    execute("INSERT INTO orders VALUES (?)", order_id)


def order_exists(order_id: str) -> bool:
    return bool(execute("SELECT id FROM orders WHERE id = ?", order_id))


def create_refund(order_id: str) -> None:
    execute("INSERT INTO refunds VALUES (?)", order_id)
