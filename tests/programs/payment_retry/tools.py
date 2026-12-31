"""The tools of program.py. A file stands in for the payment provider."""

from pathlib import Path

CHARGES = Path("charges.txt")


def charge_card(order_id: str) -> None:
    with CHARGES.open("a") as file:
        file.write(f"{order_id}\n")


def is_paid(order_id: str) -> bool:
    return CHARGES.exists() and order_id in CHARGES.read_text().split()
