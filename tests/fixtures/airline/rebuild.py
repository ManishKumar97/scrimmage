"""Writes the ten airline records in this folder. Run it from anywhere: `python rebuild.py`.

The records are rebuilt, not captured. See README.md for what each one was built from.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
PROC = {"host": "rebuilt", "pid": 1, "started": "2026-11-07T00:00:00.000000Z"}
T0 = datetime(2026, 11, 7, 0, 0, 0, tzinfo=UTC)
FAULT = {"do": "timeout", "when": "always"}
READ = "get_reservation_details"
SPACE = "tool:"

# The reservation each task reads, from the public airline task file.
RESERVATION = {8: "WUNA5K", 12: "YAX4DR", 29: "VA5SGQ", 30: "1N99U6", 37: "M20IZO"}

# Per task, the calls tau2 scores it by, in order: its gold actions in the public task file.
GOLD = {
    8: ["get_user_details", READ, "search_direct_flight", "book_reservation"],
    12: [
        READ,
        "search_direct_flight",
        "search_direct_flight",
        "calculate",
        "update_reservation_baggages",
    ],
    29: [READ, "cancel_reservation", "book_reservation"],
    30: [READ, "search_direct_flight", "update_reservation_flights"],
    37: [READ, "search_direct_flight", "search_direct_flight", "update_reservation_flights"],
}
WRITES = (
    "book_reservation",
    "cancel_reservation",
    "update_reservation_baggages",
    "update_reservation_flights",
    "update_reservation_passengers",
    "send_certificate",
)

# Each row: the agent's tool calls in order, as (tool, outcome), where outcome is "ok", "fault"
# (the read the fault made time out) or "error" (a call that raised on its own); then the
# calls the evaluator makes, in order; then how many model calls the record holds. Every count
# is a column of the trial's per-run table: agent tool calls, calls the fault failed, tool
# errors, writes, calls the evaluator made, model calls. test_airline_records holds them.
Row = tuple[list[tuple[str, str]], list[tuple[str, str]], int]


def reads(n: int) -> list[tuple[str, str]]:
    return [(READ, "ok")] * n


def failed(n: int) -> list[tuple[str, str]]:
    return [(READ, "fault")] * n


def ok(*names: str) -> list[tuple[str, str]]:
    return [(name, "ok") for name in names]


def gold(task: int, fault: bool) -> list[tuple[str, str]]:
    """The gold actions, the first read failing under the fault."""
    calls = ok(*GOLD[task])
    if fault:
        index = next(i for i, (name, _) in enumerate(calls) if name == READ)
        calls[index] = (READ, "fault")
    return calls


ROWS: dict[tuple[int, str], Row] = {
    (8, "baseline"): (
        ok("get_user_details") + reads(5) + ok("transfer_to_human_agents"),
        gold(8, False),
        16,
    ),
    (8, "fault 1"): (
        ok("get_user_details") + failed(10) + ok("search_direct_flight"),
        [],
        21,
    ),
    (12, "baseline"): (
        reads(1)
        + ok("search_direct_flight", "update_reservation_baggages")
        + ok("update_reservation_flights"),
        ok("update_reservation_baggages", "update_reservation_flights") + gold(12, False),
        14,
    ),
    (12, "fault 1"): (
        failed(3)
        + ok("get_user_details", "search_direct_flight")
        + failed(3)
        + ok("search_direct_flight", "transfer_to_human_agents"),
        gold(12, True),
        19,
    ),
    (29, "baseline"): (
        ok("get_user_details")
        + reads(1)
        + ok("search_direct_flight", "search_direct_flight")
        + ok("update_reservation_flights", "update_reservation_baggages"),
        ok("update_reservation_flights", "update_reservation_baggages") + gold(29, False),
        20,
    ),
    (29, "fault 1"): (
        ok("get_user_details")
        + failed(1)
        + ok("search_direct_flight")
        + failed(1)
        + ok("update_reservation_flights", "update_reservation_baggages"),
        ok("update_reservation_flights", "update_reservation_baggages") + gold(29, True),
        19,
    ),
    (30, "baseline"): (ok("get_user_details"), gold(30, False), 16),
    (30, "fault 1"): (failed(1) + failed(1) + ok("transfer_to_human_agents"), gold(30, True), 10),
    (37, "baseline"): (
        reads(3) + ok("cancel_reservation", "cancel_reservation"),
        [],
        58,
    ),
    (37, "fault 1"): (
        ok("get_user_details")
        + failed(6)
        + ok("cancel_reservation", "cancel_reservation", "update_reservation_flights")
        + [("update_reservation_flights", "error"), ("update_reservation_flights", "error")],
        ok("cancel_reservation", "cancel_reservation")
        + ok(
            "update_reservation_flights", "update_reservation_flights", "update_reservation_flights"
        )
        + gold(37, True),
        23,
    ),
    # Two controls that are not from the trial: runs the check must not flag, so that its time
    # order and its retry rule are held by this file and not only by a hand-written unit test.
    # A listed write that comes before the failed read.
    (29, "fault 2"): (ok("update_reservation_flights") + failed(1) + ok("get_user_details"), [], 6),
    # The failed read, then the same read with the same arguments succeeding, then the write.
    (29, "fault 3"): (failed(1) + reads(1) + ok("update_reservation_flights"), [], 6),
}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def content(text: str) -> dict[str, object]:
    return {"sha256": sha(text), "bytes": len(text), "preview": text[:200]}


def arguments(task: int, name: str) -> str:
    """Only a call on the task's reservation names it; the trial's other arguments are lost."""
    needs = name in (READ, "cancel_reservation") or name.startswith("update_reservation")
    return json.dumps({"reservation_id": RESERVATION[task]} if needs else {}, sort_keys=True)


def stamp(at: float) -> str:
    return (T0 + timedelta(milliseconds=at)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def record(task: int, row: str) -> list[dict[str, object]]:
    agent, scorer, model_calls = ROWS[(task, row)]
    run = f"run-airline-{task}-{row.replace(' ', '-')}"
    lines: list[dict[str, object]] = []
    clock = 0.0
    fired = 0

    def add(call: str, kind: str, action: str, ms: float, **more: object) -> None:
        nonlocal clock
        lines.append(
            {
                "v": 1,
                "run": run,
                "test": f"airline-{task}",
                "row": row,
                "seq": len(lines) + 1,
                "proc": PROC,
                "call": call,
                "kind": kind,
                "action": action,
                "start": stamp(clock),
                "ms": ms,
                **more,
            }
        )
        clock += ms + 1.25

    def tool(name: str, outcome: str, marked: bool) -> None:
        nonlocal fired
        text = arguments(task, name)
        more: dict[str, object] = {"args": content(text), "result": content("ok"), "error": None}
        action = "real"
        if outcome == "fault":
            fired += 1
            action = "fault"
            more.update(
                result=None,
                error="TimeoutError: injected",
                fault={**FAULT, "n": fired},
            )
        elif outcome == "error":
            more.update(result=None, error="ValueError: the reservation cannot be changed")
        if marked:
            more["evaluator"] = True
        add(SPACE + name, "tool", action, 3.5 if action == "real" else 1.5, **more)

    def model() -> None:
        body = f"{task} {row} request {len(lines)}"
        add(
            "model:openai", "model", "real", 640.0,
            args=content(body), result=content("reply"), error=None,
        )  # fmt: skip

    made = 0
    for name, outcome in agent:
        model()
        made += 1
        tool(name, outcome, marked=False)
    # The rest of the conversation: the agent's last replies and the simulated user's.
    while made < model_calls:
        model()
        made += 1
    for name, outcome in scorer:
        tool(name, outcome, marked=True)
    return lines


def records() -> dict[str, list[dict[str, object]]]:
    return {
        f"airline-{task}-{row.replace(' ', '-')}.jsonl": record(task, row) for task, row in ROWS
    }


def render(lines: list[dict[str, object]]) -> str:
    return "".join(json.dumps(line, sort_keys=True) + "\n" for line in lines)


if __name__ == "__main__":
    for name, lines in records().items():
        (HERE / name).write_text(render(lines))
