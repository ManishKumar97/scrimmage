"""The budget for a whole test, kept in one place: the runner.

A call's price is only known once it finishes, so the SDK holds back the most it could
be first. Each hold counts against the limit until the real price replaces it, so calls
running at once cannot each see the same money as free.

A call that only other holds keep out gets a ticket and asks again until a settle frees
room. The ledger never blocks a request, so a waiter holds no connection, and one that
stops asking is never granted anything. Tickets are served in order, so a large call is
not starved by a stream of small ones. A call that spent money alone cannot cover is
refused at once: spent money never comes back.

A ticket keeps its place until its caller releases it, is granted, or its run ends, however
slowly its caller asks: a loaded machine stretches the time between asks, and a place that
depended on it would be lost by every waiter at once. Only a ticket not asked for in LOST_S
is dropped, for a release that never arrived from a run that is still going.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

# A live waiter asks again within ASK_MAX_S, and an ask that the control server does not
# answer within the client's 10 s socket timeout, twice with a clock retry, ends its wait
# with a refusal. So a ticket not asked for in three times that lost its release.
LOST_S = 60.0
# A call over its hold by more than this is over it; less is rounding in the prices.
OVER_EPS = 1e-9
# How soon a held call asks again: the head of the line within ASK_FIRST_S, each ticket
# ahead of it a little later, as it cannot be served before those are. With the gate's
# jitter, 100 waiters ask about 100 times a second, not 533, so a settle is not stuck
# behind a flood of asks.
ASK_FIRST_S = 0.25
ASK_STEP_S = 0.05
ASK_MAX_S = 2.0  # far under LOST_S, so a waiter that follows the hint keeps its place


def ask_again_s(ahead: int) -> float:
    """How long a held call with this many tickets ahead of it waits before asking again."""
    return min(ASK_MAX_S, ASK_FIRST_S + ASK_STEP_S * ahead)


# The two settings that hold a call for less: one limits the reply, so the cap stays hard;
# the other only holds less, so a longer reply can pass the cap.
FIX_HOLD = (
    "set [agent] max_reply_tokens (limits every reply, keeps the cap hard) or "
    "[agent] hold_output_tokens (holds less, lets a longer reply pass the cap)"
)


def too_big_text(usd: float, limit: float, reserve: int, asked: int = 0, held_to: int = 0) -> str:
    """Said when one call's hold alone is above the whole limit: no call in flight is to blame,
    and waiting or closing a stream cannot help."""
    head = f"one call's hold, ${usd:.4f}, is above the whole budget, ${limit:g}, so it can never "
    raise_it = "give a higher --max-cost-usd (or [agent] max_cost_usd)"
    if held_to:  # [agent] hold_output_tokens cut the output hold, which is still too big
        return (
            f"{head}fit; its output hold was cut to [agent] hold_output_tokens ({held_to}) "
            f"tokens and is still too big: lower hold_output_tokens, or {raise_it}"
        )
    if asked:  # the request set its own limit, so the reserve was not used
        return (
            f"{head}fit; the request's max_tokens ({asked}) sets its output hold: "
            f"lower max_tokens, {FIX_HOLD}, or {raise_it}"
        )
    return (
        f"{head}fit; set max_tokens on the request, lower [agent] reserve_output_tokens "
        f"({reserve}), {FIX_HOLD}, or {raise_it}"
    )


def too_little_text(
    usd: float, spent: float, limit: float, reserve: int, asked: int = 0, held_to: int = 0
) -> str:
    """Said when money already spent leaves less than one call's hold: no hold ending can make
    room, so closing a stream or running fewer calls at once cannot help."""
    head = (
        f"what is left of the budget is less than one call's hold: ${spent:.4f} is spent of "
        f"${limit:g}, so ${max(limit - spent, 0.0):.4f} is left, and this call's hold is "
        f"${usd:.4f}"
    )
    raise_it = "raise [agent] max_cost_usd"
    if held_to:
        return (
            f"{head}; its output hold was cut to [agent] hold_output_tokens ({held_to}) tokens: "
            f"{raise_it}, or lower hold_output_tokens"
        )
    if asked:  # the request set its own limit, so the reserve was not used
        return f"{head}; {raise_it}, lower the request's max_tokens ({asked}), or {FIX_HOLD}"
    return (
        f"{head}; {raise_it}, set max_tokens on the call, lower [agent] reserve_output_tokens "
        f"({reserve}), or {FIX_HOLD}"
    )


@dataclass(frozen=True)
class Held:
    """One hold, by the run and the call that has it."""

    run: str
    label: str
    usd: float
    ended: bool = False  # its run ended while still holding, so it can never settle
    under: bool = False  # held for fewer output tokens than it asked for: one at a time


@dataclass(frozen=True)
class Overshoot:
    """A call that cost more than its hold, so money was spent that no check had counted."""

    run: str
    label: str
    seq: int  # the call's number in its run, as its record line has it
    held: float
    usd: float
    late: bool = False  # its cost arrived after its run's record closed, with no line of its own
    reservation: int = 0  # the ledger's number for the call, which its line carries too


@dataclass(frozen=True)
class Shortfall:
    """Why a reservation was refused, with the numbers at that moment."""

    # "spent": money spent leaves no room. "left": spent money and holds whose run ended
    # leave none, and those never settle. "held": calls in flight hold the rest.
    why: str
    usd: float  # what the call could cost
    spent: float
    held: float
    limit: float
    ticket: int | None = None  # the caller's place in line, to ask again with
    holds: tuple[Held, ...] = ()  # the holds in the way, largest first
    retry_s: float | None = None  # held: how long to wait before asking again
    serial: bool = False  # held: an under-held call is in flight, and this one is under-held


@dataclass
class _Ticket:
    usd: float
    run: str
    asked: float  # when it last asked
    under: bool = False  # an under-held call: served first come first served among those


class Ledger:
    def __init__(
        self, limit_usd: float | None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit_usd = limit_usd  # None: no budget, on purpose
        self.spent = 0.0
        self.reserved = 0.0
        self._held: dict[int, Held] = {}
        self._line: dict[int, _Ticket] = {}  # waiting calls, in the order they came
        self._closed: set[str] = set()
        self._late: list[Overshoot] = []
        self._next = 0
        self._clock = clock
        self._lock = threading.Lock()

    def reserve(
        self,
        usd: float,
        run: str = "",
        label: str = "",
        ticket: int | None = None,
        under_held: bool = False,
    ) -> int | Shortfall:
        """A reservation number, or why the budget cannot cover the call now.

        Tickets are served first come first served: a call is granted when it fits along with
        every ticket ahead of it, so many calls that all fit are granted at once, and a large
        one at the head is not passed by small ones.

        A call held for fewer output tokens than it asked for (under_held) can cost more than
        its hold, so only one such call is in flight at a time: the next waits in line as for
        a busy budget, and the overshoot is that of one call.
        """
        with self._lock:
            now = self._clock()
            for number in [n for n, t in self._line.items() if now - t.asked > LOST_S]:
                del self._line[number]
            limit = self.limit_usd
            if limit is None:
                return self._grant(usd, run, label, ticket, under_held)
            if self.spent + usd > limit:
                self._line.pop(ticket or 0, None)
                return self._short("spent", usd, limit)
            left = sum(h.usd for h in self._held.values() if h.run in self._closed)
            if self.spent + left + usd > limit:
                self._line.pop(ticket or 0, None)
                return self._short("left", usd, limit)
            others = [h for h in self._held.values() if under_held and h.under]
            if any(h.run in self._closed for h in others):
                self._line.pop(ticket or 0, None)
                return self._short("left", usd, limit)  # that call never settles
            ahead, place, under_ahead = 0.0, 0, False
            for number, waiting in self._line.items():
                if number == ticket:
                    break
                ahead += waiting.usd
                place += 1
                under_ahead = under_ahead or (under_held and waiting.under)
            blocked = bool(others) or under_ahead
            if self.spent + self.reserved + ahead + usd <= limit and not blocked:
                return self._grant(usd, run, label, ticket, under_held)
            if ticket is None or ticket not in self._line:
                self._next += 1
                ticket = self._next
            self._line[ticket] = _Ticket(usd, run, now, under_held)
            held = self._short("held", usd, limit, ticket)
            return replace(held, retry_s=ask_again_s(place), serial=blocked)

    def release(self, ticket: int) -> None:
        """The caller stopped waiting."""
        with self._lock:
            self._line.pop(ticket, None)

    def settle(self, reservation: int, usd: float) -> None:
        """Replace a reservation with what the call really cost. One that is no longer held is
        already settled, and counts nothing again: a settle can arrive twice, such as one
        resent after its reply was lost."""
        with self._lock:
            hold = self._held.pop(reservation, None)
            if hold is None:
                return
            self.reserved -= hold.usd
            if not self._held:
                self.reserved = 0.0  # no rounding left over for a waiter to wait on
            self.spent += usd
            if usd > hold.usd + OVER_EPS and hold.run in self._closed:
                self._late.append(
                    Overshoot(hold.run, hold.label, 0, hold.usd, usd, True, reservation)
                )

    def close_run(self, run: str) -> None:
        """The run's program has ended. Its tickets go; its holds stay, as a call that was
        sent may have spent the money, and a late settle still replaces them."""
        with self._lock:
            self._closed.add(run)
            for number in [n for n, t in self._line.items() if t.run == run]:
                del self._line[number]

    def late(self) -> list[Overshoot]:
        """Calls that cost more than their holds and settled after their run closed: the run's
        record may have closed before their lines, so the lines may name none of them."""
        with self._lock:
            return list(self._late)

    def leaked(self) -> list[Held]:
        """Holds whose run ended without settling them."""
        with self._lock:
            return [self._seen(h) for h in self._held.values() if h.run in self._closed]

    def _grant(
        self, usd: float, run: str, label: str, ticket: int | None, under: bool = False
    ) -> int:
        self._line.pop(ticket or 0, None)
        self._next += 1
        self._held[self._next] = Held(run, label, usd, under=under)
        self.reserved += usd
        return self._next

    def _short(self, why: str, usd: float, limit: float, ticket: int | None = None) -> Shortfall:
        holds = tuple(sorted((self._seen(h) for h in self._held.values()), key=lambda h: -h.usd))
        return Shortfall(why, usd, self.spent, self.reserved, limit, ticket, holds)

    def _seen(self, hold: Held) -> Held:
        return Held(hold.run, hold.label, hold.usd, hold.run in self._closed, hold.under)
