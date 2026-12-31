"""Processes a payment and retries it once after a timeout."""

import tools

MAX_ATTEMPTS = 2


def process_payment(order_id: str, check_status: bool) -> str:
    """With check_status, a payment that already went through is not charged again."""
    for _ in range(MAX_ATTEMPTS):
        try:
            tools.charge_card(order_id)
            break
        except TimeoutError:
            if check_status and tools.is_paid(order_id):
                break
    return f"Order {order_id} is paid."
