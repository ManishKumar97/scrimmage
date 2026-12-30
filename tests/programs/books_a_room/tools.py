"""The tool of program.py. It keeps the bookings in a file."""

from pathlib import Path

BOOKINGS = Path("bookings.txt")
ROOMS = [4, 5, 6]


def book_room(number: int) -> bool:
    if number not in ROOMS:
        return False
    with BOOKINGS.open("a") as file:
        file.write(f"{number}\n")
    return True
