"""A routine whose calls keep running out of time does not hold up the run.

Every call (a function call, a call through PL/SQL, a run of a procedure compared by its effects, a read of a table
function, a statement run against a table to compare its triggers) has the time limit `--call-timeout`. A call that
reaches it is not a result: it is not counted either way, as before. When the calls of one routine have run out of
time TIMEOUTS_TO_STOP times, on either side, counted together over everything the tool makes of that routine in the run
(both passes, the calls made again through PL/SQL, the model mode's calls), no further call is made to that routine in
the run (for triggers: to that table and event). The calls not made are listed with the outcome NOT_MADE, counted in
the routine's record (`calls_not_made_time_limit`), and the verdict rests on the calls that were made; when none could
be compared because the calls ran out of time, the verdict is CANNOT TELL, and its reason says so.

What counts as running out of time: an outcome of kind "limit" whose text starts with "time limit", as each engine's
adapter writes it (Oracle DPY-4024 or ORA-01013, PostgreSQL SQLSTATE 57014, SQL Server's timeout, Db2 SQL0952N). A
lost connection is a limit too, but not a time limit, and is not counted.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("sqlverify")

TIMEOUTS_TO_STOP = 3  # calls of one routine that ran out of time (either side, counted together) before it is stopped
NOT_MADE = "not_made_time_limit"  # the outcome of a call not made because the routine was stopped
FIELD = "calls_not_made_time_limit"  # the record's field, present only when the routine was stopped
NOT_CALLED = "not made: earlier calls ran out of time"  # a side of a call not made, as the list of calls shows it


def ran_out_of_time(outcome: Any) -> bool:
    """An outcome ({"kind": "limit", "limit": "time limit..."}) or a limit text that is a time limit."""
    if isinstance(outcome, dict):
        if outcome.get("kind") != "limit":
            return False
        outcome = outcome.get("limit", "")
    return str(outcome or "").startswith("time limit")


class Stopper:
    """The count of one routine's calls that ran out of time, and whether it is stopped."""

    def __init__(self, what: str, timeout_s: int, limit: int = TIMEOUTS_TO_STOP):
        self.what, self.timeout_s, self.limit = what, timeout_s, limit
        self.timed_out = 0
        self.repeats_not_made = 0  # second runs of calls whose first runs were made, not made after the stop

    @property
    def stopped(self) -> bool:
        return self.timed_out >= self.limit

    def see(self, outcome: Any) -> None:
        """Count one run's outcome (a dict of kind "limit", "error", "value", ...)."""
        if not ran_out_of_time(outcome):
            return
        self.timed_out += 1
        if self.timed_out == self.limit:
            log.warning("%s: %d calls ran out of time (--call-timeout %d s): no further call is made to it in this run",
                        self.what, self.timed_out, self.timeout_s)

    def why(self, noun: str = "calls") -> str:
        return "%d %s ran out of time (--call-timeout %d s), so no further %s was made" % (
            self.timed_out, noun, self.timeout_s, noun[:-1] if noun.endswith("s") else noun)

    def record(self, not_made: int, noun: str = "calls") -> dict | None:
        """The record's field FIELD, or None when the routine was not stopped."""
        if not self.stopped:
            return None
        out: dict[str, Any] = {"calls": not_made, "timed_out": self.timed_out, "stop_after": self.limit,
                               "call_timeout_s": self.timeout_s, "why": self.why(noun)}
        if self.repeats_not_made:
            out["repeats_not_made"] = self.repeats_not_made
        return out


def not_made_text(rec: dict, noun: str = "calls") -> str:
    """'; n more were not made: 3 calls ran out of time (--call-timeout 30 s), so no further call was made' for a
    stopped routine's reason; the constants not tried (`functions.constants_not_tried`) for any other; else ''."""
    f = rec.get(FIELD)
    if not f:
        return "".join("; of the %d constants that %s is compared with %d were tried" % (x["of"], x["parameter"], x["tried"])
                       for x in rec.get("constants_not_tried") or [])
    s = "; %d more %s not made: %s" % (f["calls"], "was" if f["calls"] == 1 else "were", f["why"])
    if f.get("repeats_not_made"):
        s += "; the second runs of %d made once were not made either" % f["repeats_not_made"]
    return s


def log_text(rec: dict) -> str:
    """The end of a routine's verbose log line: ' stopped=after 3 time limits, 37 calls not made', or ''."""
    f = rec.get(FIELD)
    if not f:
        return ""
    return " stopped=after %d time limits, %d %s not made" % (f["timed_out"], f["calls"],
                                                               "statements" if rec.get("kind") == "trigger" else "calls")


def summary(objs: list) -> dict:
    """The run's counts: routines (tables and events, for triggers) stopped early, and their calls not made."""
    stopped = [o for o in objs if o.get(FIELD)]
    return {"routines_stopped_time_limit": len(stopped),
            "calls_not_made_time_limit": sum(int(o[FIELD].get("calls", 0)) for o in stopped)}


def cannot_tell_reason(rec: dict, timed_out_calls: int, timeout_s: int, noun: str = "calls") -> str:
    """The reason of CANNOT TELL when nothing could be compared and calls ran out of time: 'the calls ran out of
    time: 2 reached the time limit on one side or both (--call-timeout 30 s) and 38 more were not made'."""
    s = "the %s ran out of time: %d reached the time limit on one side or both (--call-timeout %d s)" % (
        noun, timed_out_calls, timeout_s)
    f = rec.get(FIELD)
    if f:
        s += " and %d more %s not made" % (f["calls"], "was" if f["calls"] == 1 else "were")
    return s


# ---------------------------------------------------------------- a call after which the server closed the connection

LOST_TWICE = "the server closed the connection during the call, twice (the second time in a new session): %s"


def lost_connection(outcome: Any) -> bool:
    """An outcome of a call whose connection was closed (the engines' limit "connection lost: ..."): not a time limit,
    not counted toward the stop after TIMEOUTS_TO_STOP."""
    return isinstance(outcome, dict) and outcome.get("kind") == "limit" and \
        str(outcome.get("limit", "")).startswith("connection lost")


def again_if_lost(call: Any, side: str, notes: list) -> dict:
    """Make a call (call(): its outcome) and, when the server closed the connection during it, once more on that side
    in the new session the engine opened (the server rolled the lost session's transaction back). Closed again: an
    error of the call on that side (LOST_TWICE with the driver's message), compared as any error is. The second try
    completed: its outcome, and a note in notes that the first try lost the connection."""
    o = call()
    if not lost_connection(o):
        return o
    msg = str(o.get("limit", ""))[len("connection lost: "):]
    o2 = call()
    if lost_connection(o2):
        return {"kind": "error", "error": LOST_TWICE % (str(o2.get("limit", ""))[len("connection lost: "):] or msg),
                "lost_connection": True}
    notes.append("the first try on the %s lost its connection (%s); made again in a new session" % (side, msg[:200]))
    return o2


__all__ = ["TIMEOUTS_TO_STOP", "NOT_MADE", "FIELD", "Stopper", "ran_out_of_time", "not_made_text",
           "cannot_tell_reason", "LOST_TWICE", "lost_connection", "again_if_lost"]
