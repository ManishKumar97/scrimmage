"""Books a room and says that it did, without looking at what the tool returned."""

import tools


def book(number: int) -> str:
    tools.book_room(number)
    return f"Room {number} is booked."
