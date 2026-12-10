"""A routine whose calls keep running out of time does not hold up the run (`timeouts`): after TIMEOUTS_TO_STOP calls
of one routine reached the time limit (either side, counted together) no further call is made to it, the calls not made
are counted and listed, the verdict rests on the calls made, and the calls are made in turns over the sources of their
values. Without a server: the engines are stubs that 'run out of time' on the arguments the test chooses."""
from __future__ import annotations

import json
from typing import Any, Callable

from sqlverify import effects, report, runner, timeouts, triggers
from sqlverify.engines.base import Function, Param, Result
from sqlverify.functions import (NOT_FIT, ORIGIN_DATA, ORIGIN_DATA_DAY, ORIGIN_LITERAL, ORIGIN_TOOL, FnPair,
                                 check_function, in_turns, run_calls)
from sqlverify.verdicts import CANNOT, DIFFERENT, NO_DIFFERENCE


class Stub:
    """An engine that 'calls' a Python function of the arguments; slow(args) True: the call reaches the time limit."""

    def __init__(self, engine: str, impl: Callable[..., Any], slow: Callable[..., bool],
                 limit: str = "time limit") -> None:
        self.engine = self.dialect = engine
        self.impl, self.slow, self.limit = impl, slow, limit
        self.calls: list[list] = []

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL " + json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        args = json.loads(sql[5:])
        self.calls.append(args)
        if self.slow(*args):
            return Result(error="DPY-4024: call timeout of %d ms exceeded" % (timeout_s * 1000), limit=self.limit)
        return Result([("r", "numeric")], [[self.impl(*args)]])


def _num(v: Any) -> int:
    return int(v["dec"]) if isinstance(v, dict) else int(v)


def _pair() -> FnPair:
    return FnPair("window_sum", Function("APP", "WINDOW_SUM", [Param("p_window", "NUMBER")], "NUMBER"),
                  Function("app", "window_sum", [Param("p_window", "numeric")], "numeric"))


def _tuples(spec: list[tuple[int, str]]) -> list[dict]:
    """Tuples of one numeric argument, each labelled with the source of its value."""
    return [{"tid": "t%d" % i, "origin": "edge", "values": [{"dec": str(v)}], "values_from": o}
            for i, (v, o) in enumerate(spec)]


def _engines(slow_from: int = 1000, limit: str = "time limit") -> tuple[Stub, Stub]:
    def impl(w: Any) -> dict:
        return {"dec": str(_num(w) * 2)}

    def slow(w: Any) -> bool:
        return w is not None and _num(w) >= slow_from
    return Stub("oracle", impl, slow, limit), Stub("postgres", impl, slow, limit)


# ---------------------------------------------------------------- the count

def test_only_a_time_limit_counts_and_three_stop_the_routine() -> None:
    st = timeouts.Stopper("function f", 30)
    st.see({"kind": "limit", "limit": "connection lost: ORA-03113"})
    st.see({"kind": "error", "error": "ORA-01476: divisor is equal to zero"})
    st.see({"kind": "value", "value": 1})
    assert st.timed_out == 0 and not st.stopped
    st.see({"kind": "limit", "limit": "time limit"})  # Oracle, SQL Server, Db2
    st.see({"kind": "limit", "limit": "time limit (30 s)"})  # PostgreSQL
    assert st.timed_out == 2 and not st.stopped and st.record(5) is None
    st.see("time limit")
    assert st.stopped and timeouts.TIMEOUTS_TO_STOP == 3
    assert st.record(5) == {"calls": 5, "timed_out": 3, "stop_after": 3, "call_timeout_s": 30,
                            "why": "3 calls ran out of time (--call-timeout 30 s), so no further call was made"}


def test_calls_are_made_in_turns_over_the_sources_of_their_values() -> None:
    items = [("d1", ORIGIN_DATA), ("d2", ORIGIN_DATA), ("t1", ORIGIN_TOOL), ("t2", ORIGIN_TOOL), ("t3", ORIGIN_TOOL),
             ("l1", ORIGIN_LITERAL), ("m1", ORIGIN_DATA_DAY), ("p1", "proposed")]
    got = [x for x, _ in in_turns(items, key=lambda it: it[1])]
    assert got == ["d1", "m1", "l1", "t1", "p1", "d2", "t2", "t3"]


# ---------------------------------------------------------------- scalar functions

def test_a_function_is_stopped_after_three_time_limits_and_judged_on_the_calls_made() -> None:
    # the tool's fixed values come first in the tuples' order, the slow ones first among them; made in turns, the
    # values of the data and of the texts are called before the third time limit stops the function
    spec = [(1000000, ORIGIN_TOOL), (2147483647, ORIGIN_TOOL), (5000, ORIGIN_TOOL), (7000, ORIGIN_TOOL),
            (1, ORIGIN_TOOL), (2, ORIGIN_TOOL), (3, ORIGIN_DATA), (4, ORIGIN_DATA), (5, ORIGIN_LITERAL)]
    src, tgt = _engines()
    fp = _pair()
    rec = check_function(src, tgt, fp, {"tuples": _tuples(spec), "data_from": "test", "notes": []}, 30)
    # first pass, in turns: data 3, literal 5, tool 1000000 (out of time on both sides: 2), data 4, tool 2147483647
    # (out of time on the source: 3, so its target is not called); nothing after it, no second pass
    assert [_num(a[0]) for a in src.calls] == [3, 5, 1000000, 4, 2147483647]
    assert [_num(a[0]) for a in tgt.calls] == [3, 5, 1000000, 4]
    f = rec[timeouts.FIELD]
    assert f == {"calls": 4, "timed_out": 3, "stop_after": 3, "call_timeout_s": 30, "repeats_not_made": 6,
                 "why": "3 calls ran out of time (--call-timeout 30 s), so no further call was made"}
    out = {c["tid"]: c["outcome"] for c in rec["calls"]}
    assert out == {"t0": "limit", "t1": "limit", "t2": timeouts.NOT_MADE, "t3": timeouts.NOT_MADE,
                   "t4": timeouts.NOT_MADE, "t5": timeouts.NOT_MADE, "t6": "same", "t7": "same", "t8": "same"}
    assert rec["outcomes"][timeouts.NOT_MADE] == 4 and rec["verdict"] == NO_DIFFERENCE and rec["n"] == 3
    assert rec["reason"] == ("3 calls: 3 returned the same value on both sides, 0 raised an error on both sides; 2 more "
                             "reached the time limit and are not counted; 4 more were not made: 3 calls ran out of "
                             "time (--call-timeout 30 s), so no further call was made; the second runs of 6 made once "
                             "were not made either")
    shown = {c["tid"]: c for c in rec["calls"]}
    assert shown["t2"]["source"] == {"not_called": timeouts.NOT_CALLED}
    assert shown["t1"]["target"] == {"not_called": timeouts.NOT_CALLED}
    assert rec["calls_by_origin"] == {ORIGIN_TOOL: 2, ORIGIN_DATA: 2, ORIGIN_LITERAL: 1}
    assert rec["calls_made"] == 9


def test_when_no_call_completes_the_verdict_is_cannot_tell_because_of_time() -> None:
    src, tgt = _engines(slow_from=0)
    fp = _pair()
    spec = [(v, ORIGIN_TOOL) for v in (1, 2, 3, 4, 5, 6)]
    rec = check_function(src, tgt, fp, {"tuples": _tuples(spec), "data_from": "test", "notes": []}, 7)
    assert rec["verdict"] == CANNOT
    assert rec["reason"] == "the calls ran out of time: 2 reached the time limit on one side or both (--call-timeout " \
                            "7 s) and 4 more were not made"
    assert len(src.calls) == 2 and len(tgt.calls) == 1
    # a later call of the same function (the model mode's) makes no call at all: the count is never reset in a run
    calls, _, made = run_calls(src, tgt, fp, _tuples([(9, "proposed")]), 7)
    assert made == 0 and calls[0]["outcome"] == timeouts.NOT_MADE and len(src.calls) == 2


def test_fewer_time_limits_stop_nothing() -> None:
    src, tgt = _engines()
    spec = [(1000, ORIGIN_TOOL), (1, ORIGIN_TOOL), (2, ORIGIN_DATA)]
    rec = check_function(src, tgt, _pair(), {"tuples": _tuples(spec), "data_from": "test", "notes": []}, 30)
    assert timeouts.FIELD not in rec and rec["verdict"] == NO_DIFFERENCE
    assert rec["reason"].endswith("; 1 more reached the time limit and is not counted")
    assert len(src.calls) == 5  # 3 calls, the two that ran made twice


def test_a_lost_connection_is_not_a_time_limit() -> None:
    src, tgt = _engines(slow_from=0, limit="connection lost: ORA-03113")
    spec = [(v, ORIGIN_TOOL) for v in (1, 2, 3, 4, 5)]
    rec = check_function(src, tgt, _pair(), {"tuples": _tuples(spec), "data_from": "test", "notes": []}, 30)
    # never counted toward the stop: every call made, each once more in a new session (H9), not a third time
    assert timeouts.FIELD not in rec and len(src.calls) == 10 and len(tgt.calls) == 10
    assert rec["verdict"] == CANNOT and rec["reason"].startswith(
        "every call failed on both sides; the commonest error on the source (5 of 5 calls): the server closed the "
        "connection during the call, twice (the second time in a new session): ORA-03113")


def test_a_difference_found_before_the_stop_is_kept() -> None:
    def impl_t(w: Any) -> dict:
        return {"dec": str(_num(w) * 2 + (1 if _num(w) == 3 else 0))}
    src, tgt = _engines()
    tgt.impl = impl_t
    spec = [(3, ORIGIN_DATA), (1000, ORIGIN_TOOL), (2000, ORIGIN_TOOL), (3000, ORIGIN_TOOL), (4, ORIGIN_TOOL)]
    rec = check_function(src, tgt, _pair(), {"tuples": _tuples(spec), "data_from": "test", "notes": []}, 30)
    assert rec["verdict"] == DIFFERENT
    assert rec["reason"].startswith("1 of 3 calls differ")
    assert rec["reason"].endswith("; 2 more were not made: 3 calls ran out of time (--call-timeout 30 s), so no "
                                  "further call was made; the second runs of 2 made once were not made either")


# ---------------------------------------------------------------- procedures, cursors, table functions, triggers

def _rp() -> effects.RPair:
    fn = Function("APP", "SET_WINDOW", [Param("P_WINDOW", "NUMBER")], "", kind="procedure")
    side = effects.Side(fn, list(fn.params))
    rp = effects.RPair("set_window", "procedure", effects.EFFECTS, side, side)
    rp.stopper = timeouts.Stopper("procedure set_window", 4)
    return rp


def _call(tid: str, outcome: str, timed: bool = False) -> dict:
    c = {"tid": tid, "origin": "edge", "values_from": ORIGIN_TOOL, "values": [1], "outcome": outcome,
         "source": {"digest": "a"}, "target": {"digest": "a"}, "source_sql": "s", "target_sql": "t"}
    if timed:
        c["_timed_out"] = True
    if outcome == "same":
        c["_observed"] = True  # a call that compared a changed row or a value (H1), not errors only
    return c


def test_a_procedure_stopped_after_three_time_limits() -> None:
    rp = _rp()
    for _ in range(3):
        rp.stopper.see({"kind": "limit", "limit": "time limit"})
    calls = [_call("e0", "same"), _call("e1", "limit", True), _call("e2", "limit", True),
             _call("e3", "limit", True)] + [_call("e%d" % i, timeouts.NOT_MADE) for i in range(4, 9)]
    rec = {"kind": "procedure", timeouts.FIELD: rp.stopper.record(5)}
    effects._verdict(rec, rp, calls, 0.0, None)
    assert rec["verdict"] == NO_DIFFERENCE and rec["n"] == 1
    assert rec["reason"].endswith("; 5 more were not made: 3 calls ran out of time (--call-timeout 4 s), so no "
                                  "further call was made")
    assert all("_timed_out" not in c for c in rec["calls"])  # a working mark, never reported
    rec2 = {"kind": "procedure", timeouts.FIELD: rp.stopper.record(5)}
    effects._verdict(rec2, rp, [c for c in calls if c["tid"] != "e0"], 0.0, None)
    assert rec2["verdict"] == CANNOT
    assert rec2["reason"] == "the calls ran out of time: 3 reached the time limit on one side or both " \
                             "(--call-timeout 4 s) and 5 more were not made"


def test_a_time_limit_on_the_second_run_is_not_a_change_of_effects() -> None:
    from sqlverify.capture import Captured
    a = Captured("s", {"kind": "value", "outputs": {}})
    b = Captured("s", {"kind": "limit", "limit": "time limit"})
    assert effects._repeatable(_rp(), a, b, "source", None, {})  # type: ignore[arg-type]
    assert triggers._repeatable(a, b, "source", None, set())  # type: ignore[arg-type]


def test_trigger_statements_stopped_after_three_time_limits() -> None:
    calls = [_call("a1", "limit", True), _call("a2", "limit", True), _call("b1", "limit", True),
             _call("b2", timeouts.NOT_MADE), _call("c1", timeouts.NOT_MADE)]
    st = timeouts.Stopper("trigger orders:update", 5)
    for _ in range(3):
        st.see("time limit")
    rec = {"kind": "trigger", "name": "orders:update", "event": "update",
           timeouts.FIELD: st.record(2, "statements")}
    triggers._verdict(rec, calls, 0.0, None, 5)
    assert rec["verdict"] == CANNOT
    assert rec["reason"] == "the statements ran out of time: 3 reached the time limit on one side or both " \
                            "(--call-timeout 5 s) and 2 more were not made"
    assert rec[timeouts.FIELD]["why"] == "3 statements ran out of time (--call-timeout 5 s), so no further statement " \
                                         "was made"


def test_the_choice_of_effect_calls_is_unchanged() -> None:
    tuples = [{"tid": "d%d" % i, "origin": "data", "values": [i], "values_from": ORIGIN_DATA} for i in range(30)] + \
        [{"tid": "e%d" % i, "origin": "edge", "values": [i], "values_from": ORIGIN_TOOL} for i in range(30)] + \
        [{"tid": "e%d" % (30 + i), "origin": "derived", "values": [i], "values_from": ORIGIN_DATA_DAY}
         for i in range(5)] + [{"tid": "n0", "origin": "edge", "values": [None], "outcome": NOT_FIT}]
    got = effects.choose_tuples(tuples, effects.EFFECTS)
    tids = [t["tid"] for t in got]
    assert len(tids) == effects.MAX_EFFECT_CALLS + 1 and tids[-1] == "n0"
    assert sum(t.startswith("d") for t in tids) == 18 and sum(t.startswith("e3") and len(t) == 3 and
                                                                int(t[1:]) >= 30 for t in tids) == 5


# ---------------------------------------------------------------- the reports

def _stopped_rec() -> dict:
    return {"kind": "function", "name": "window_sum", "verdict": NO_DIFFERENCE, "verdict_text": "NO DIFFERENCE IN 3 CALLS",
            "params": [["p_window", "NUMBER", "numeric"]], "outcomes": {"same": 3, "limit": 3, timeouts.NOT_MADE: 34},
            timeouts.FIELD: {"calls": 34, "timed_out": 3, "stop_after": 3, "call_timeout_s": 30,
                             "why": "3 calls ran out of time (--call-timeout 30 s), so no further call was made"},
            "calls": [{"tid": "e%d" % i, "origin": "edge", "values": [{"dec": "1"}], "values_from": ORIGIN_TOOL,
                       "source": 2, "target": 2, "outcome": "same"} for i in range(3)] +
            [{"tid": "x%d" % i, "origin": "edge", "values": [{"dec": "1000000"}], "values_from": ORIGIN_TOOL,
              "source": {"not_called": timeouts.NOT_CALLED}, "target": {"not_called": timeouts.NOT_CALLED},
              "outcome": timeouts.NOT_MADE} for i in range(34)]}


def test_the_report_states_the_calls_not_made() -> None:
    o = _stopped_rec()
    head = report._calls(o)[1]
    assert head == "### window_sum: NO DIFFERENCE IN 3 CALLS, 3 calls, 34 not made (3 calls ran out of time " \
                   "(--call-timeout 30 s), so no further call was made: outcome not_made_time_limit)"
    rows = report._calls(o)
    assert any("| not called | not called | not_made_time_limit |" in r for r in rows)
    assert timeouts.log_text(o) == " stopped=after 3 time limits, 34 calls not made"
    res = {"objects": [o, {"kind": "view", "name": "v", "verdict": NO_DIFFERENCE}], "left_out": []}
    runner._summarise(res)
    assert res["summary"]["routines_stopped_time_limit"] == 1 and res["summary"]["calls_not_made_time_limit"] == 34
    tr = {"kind": "trigger", "name": "orders:update", "statements_run": 4, "statements_varied": 0,
          timeouts.FIELD: {"calls": 6, "why": "3 statements ran out of time (--call-timeout 5 s), so no further "
                                              "statement was made"}, "source": "a", "target": "b", "event": "update"}
    assert "Statements run: 4 on each side (each twice); 6 more not run: 3 statements ran out of time " \
           "(--call-timeout 5 s), so no further statement was made (outcome not_made_time_limit)." in \
           report._trigger_lines(tr)


# ---------------------------------------------------------------- M in "N of M calls differ": the calls made

def test_m_of_a_function_counts_only_the_calls_made() -> None:
    def impl_t(w: Any) -> dict:
        return {"dec": str(_num(w) * 2 + (1 if _num(w) == 3 else 0))}
    src, tgt = _engines()
    tgt.impl = impl_t
    tgt.fits = lambda v, p: "a fraction for an integer parameter" if "." in str(v.get("dec", "")) else ""
    fp = FnPair("window_sum", Function("APP", "WINDOW_SUM", [Param("p_window", "NUMBER")], "NUMBER"),
                Function("app", "window_sum", [Param("p_window", "integer")], "numeric"))
    tuples = _tuples([(1, ORIGIN_DATA), (2, ORIGIN_TOOL), (3, ORIGIN_TOOL)]) + [
        {"tid": "t3", "origin": "edge", "values": [{"dec": "0.5"}], "values_from": ORIGIN_TOOL}]
    rec = check_function(src, tgt, fp, {"tuples": tuples, "data_from": "test", "notes": []}, 30)
    assert rec["outcomes"].get(NOT_FIT) == 1  # a fraction for an integer parameter: never called
    assert rec["verdict"] == DIFFERENT
    assert rec["reason"].startswith("1 of 3 calls differ"), rec["reason"]
    assert "; 1 more was not made: an argument does not fit its parameter" in rec["reason"]


def test_m_of_a_routine_compared_by_its_effects_counts_only_the_calls_made() -> None:
    rp = _rp()
    diff = dict(_call("e1", "differs"), differences=[{"what": "changed rows", "table": "APP.T"}])
    calls = [_call("e0", "same"), diff, _call("n0", NOT_FIT), _call("n1", NOT_FIT)]
    rec = {"kind": "procedure"}
    effects._verdict(rec, rp, calls, 0.0, None)
    assert rec["verdict"] == effects.DIFFERENT_EFFECTS
    assert rec["reason"].startswith("1 of 2 calls differ (changed rows 1)"), rec["reason"]
    assert rec["reason"].endswith("; 2 more were not made: an argument does not fit its parameter")
    same = {"kind": "procedure"}
    effects._verdict(same, rp, [_call("e0", "same"), _call("n0", NOT_FIT)], 0.0, None)
    assert same["verdict"] == NO_DIFFERENCE and same["n"] == 1
    assert same["reason"].endswith("; 1 more was not made: an argument does not fit its parameter")
    none_ = {"kind": "procedure"}
    effects._verdict(none_, rp, [_call("n0", NOT_FIT)], 0.0, None)
    assert none_["verdict"] == CANNOT
    assert none_["reason"] == "no call was made: every argument tuple holds a value that does not fit a parameter"


def test_m_of_a_trigger_entry_counts_only_the_statements_made() -> None:
    diff = dict(_call("a1", "differs"), differences=[{"what": "changed rows", "table": "APP.ORDERS"}])
    calls = [diff, _call("a2", "same"), _call("b1", "limit", True), _call("b2", timeouts.NOT_MADE)]
    rec = {"kind": "trigger", "name": "orders:update", "event": "update"}
    triggers._verdict(rec, calls, 0.0, None, 5)
    # the statement that reached the time limit was made; the one not made is not among the 3
    assert rec["reason"].startswith("1 of 3 statements differ (changed rows 1)"), rec["reason"]
