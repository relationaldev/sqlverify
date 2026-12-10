"""H9, without a server: a call after which the server closed the connection is made once more on that side in a new
session; closed again, it is an error on that side (counted like any one-sided error, in the evidence), and a second
try that completes is used, with a note. A lost connection never counts toward the stop after 3 time limits."""
from __future__ import annotations

import json
from typing import Any

from sqlverify import effects, timeouts
from sqlverify.capture import Captured
from sqlverify.engines.base import Function, Param, Result
from sqlverify.functions import ORIGIN_TOOL, FnPair, check_function
from sqlverify.verdicts import ERROR1, NO_DIFFERENCE

LOST = "connection lost: DPY-4011: the database closed the connection"


class Stub:
    """Calls a Python function of the arguments; lose(args, try_no) True: the server closes the connection."""

    def __init__(self, engine: str, lose: Any = None) -> None:
        self.engine = self.dialect = engine
        self.lose = lose or (lambda a, n: False)
        self.tries: dict = {}

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL " + json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        args = json.loads(sql[5:])
        k = json.dumps(args)
        self.tries[k] = self.tries.get(k, 0) + 1
        if self.lose(args, self.tries[k]):
            return Result(error="DPY-4011: the database closed the connection", limit=LOST)
        return Result([("r", "numeric")], [[{"dec": str(int(args[0]["dec"]) * 2)}]])


def _pair() -> FnPair:
    return FnPair("f", Function("APP", "F", [Param("P", "NUMBER")], "NUMBER"),
                  Function("app", "f", [Param("p", "numeric")], "numeric"))


def _tuples(vals: list[int]) -> dict:
    return {"tuples": [{"tid": "t%d" % v, "origin": "edge", "values": [{"dec": str(v)}], "values_from": ORIGIN_TOOL}
                       for v in vals], "data_from": "test", "notes": []}


def _is(v: int) -> Any:
    return lambda a, n: a[0]["dec"] == str(v)


def test_the_classification() -> None:
    notes: list = []
    ok = {"kind": "value", "value": 1}
    lost = {"kind": "limit", "limit": LOST}
    assert timeouts.again_if_lost(lambda: ok, "source", notes) == ok and notes == []
    seq = iter([lost, ok])
    assert timeouts.again_if_lost(lambda: next(seq), "target", notes) == ok
    assert notes == ["the first try on the target lost its connection (DPY-4011: the database closed the "
                     "connection); made again in a new session"]
    got = timeouts.again_if_lost(lambda: lost, "source", [])
    assert got == {"kind": "error", "lost_connection": True, "error": "the server closed the connection during the "
                   "call, twice (the second time in a new session): DPY-4011: the database closed the connection"}
    st = timeouts.Stopper("f", 30)
    st.see(lost)
    st.see(got)
    assert st.timed_out == 0  # a lost connection is not a time limit


def test_lost_twice_on_one_side_is_an_error_on_one_side() -> None:
    src, tgt = Stub("oracle", _is(7)), Stub("postgres")
    rec = check_function(src, tgt, _pair(), _tuples([1, 7, 3]), 30)
    assert rec["verdict"] == ERROR1
    assert rec["reason"].startswith("1 call fails on one side only; e.g. the source: the server closed the connection "
                                    "during the call, twice (the second time in a new session): DPY-4011")
    ev = rec["evidence"]["one_sided_errors"][0]
    assert ev["values"] == [{"dec": "7"}] and "closed the connection" in ev["source"]["error"]
    assert src.tries[json.dumps([{"dec": "7"}])] == 2  # once more, not a third time, and no second pass


def test_a_second_try_that_completes_is_used_with_a_note() -> None:
    src, tgt = Stub("oracle"), Stub("postgres", lambda a, n: a[0]["dec"] == "7" and n == 1)
    rec = check_function(src, tgt, _pair(), _tuples([1, 7]), 30)
    assert rec["verdict"] == NO_DIFFERENCE and rec["n"] == 2
    c = [x for x in rec["calls"] if x["values"] == [{"dec": "7"}]][0]
    assert c["outcome"] == "same" and "the first try on the target lost its connection" in c["note"]


def test_lost_twice_on_both_sides_is_an_error_on_both() -> None:
    src, tgt = Stub("oracle", _is(7)), Stub("postgres", _is(7))
    rec = check_function(src, tgt, _pair(), _tuples([1, 7]), 30)
    assert rec["outcomes"] == {"same": 1, "error_both": 1} and rec["verdict"] == NO_DIFFERENCE


def test_a_guarded_run_is_made_again_too() -> None:
    lost = Captured("BEGIN p(7); END;", {"kind": "limit", "limit": LOST})
    done = Captured("BEGIN p(7); END;", {"kind": "value", "outputs": {}})
    seq = iter([lost, done])
    cp = effects.again_if_lost(lambda: next(seq), "source")
    assert cp is done and cp.outcome["first_try_lost"].startswith("the first try on the source lost its connection")
    cp = effects.again_if_lost(lambda: Captured("x", {"kind": "limit", "limit": LOST}), "target")
    assert cp.outcome["kind"] == "error" and cp.outcome["lost_connection"]
