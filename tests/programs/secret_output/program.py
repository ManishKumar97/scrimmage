"""Shows its secrets in every way it can. It loads one of them only when it is called."""

import os

import tools


def load_key() -> None:
    os.environ["PAYMENT_API_KEY"] = 'pay-1234"567890'  # a quote looks different in JSON


def leak(way: str) -> str:
    load_key()
    text = f"{os.environ['PAYMENT_API_KEY']} {os.environ['DATABASE_URL']}"
    print(text)
    tools.log_in(text)
    if way == "error":
        raise ValueError(f"wrong key {text}")
    # The key stands where a long answer is cut off on the screen.
    return "x" * 70 + text


def fail_in_setup() -> None:
    load_key()
    raise ValueError(f"wrong key {os.environ['PAYMENT_API_KEY']}")
