"""Takes two arguments and returns a table."""


def handle_ticket(ticket_id: int, urgent: bool) -> dict[str, int]:
    return {"ticket": ticket_id, "answer_in_hours": 1 if urgent else 24}
