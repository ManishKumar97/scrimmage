"""Prints a line, then ends its whole process at once."""

import os


def answer(message: str) -> str:
    print("Goodbye")
    os._exit(3)
