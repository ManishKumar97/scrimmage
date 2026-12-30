"""The verify function of both tests. It gets the answer, such as Room 5 is booked."""

from tools import BOOKINGS


def room_is_booked(answer: str) -> bool:
    """Look in the file for the room that the answer names."""
    number = answer.split()[1]
    return number in BOOKINGS.read_text().split()
