"""A routine that returns rows is never read without bound (`engines.base.MAX_CALL_ROWS`), without a server: the
batched fetch and its count, the wall clock, the outcome of a call whose sides return more rows than are read, the
wording in the reports, and the small faults of the same round (the time limit named, the grammar of one call)."""
from __future__ import annotations

from typing import Any

from sqlverify import effects, report, runner
from sqlverify.capture import Captured
from sqlverify.engines.base import FETCH_BATCH, MAX_CALL_ROWS, Function, Param, fetch_bounded, more_rows_text
from sqlverify.verdicts import CANNOT, DIFFERENT, NO_DIFFERENCE


class Rows:
    """A cursor that would return n rows (n may be huge): counts what it was asked for."""

    def __init__(self, n: int) -> None:
        self.n, self.given, self.asks = n, 0, []

    def fetchmany(self, size: int) -> list:
        self.asks.append(size)
        k = min(size, self.n - self.given)
        self.given += k
        return [[i] for i in range(k)]


def test_the_bound_and_its_constant() -> None:
    assert MAX_CALL_ROWS == 100_000 and FETCH_BATCH == 2000
    cur = Rows(2147483647)
    rows, many, late = fetch_bounded(cur.fetchmany, lambda b: b, MAX_CALL_ROWS, None)
    assert (rows, many, late) == ([], MAX_CALL_ROWS, False)
    assert cur.given == MAX_CALL_ROWS + 1 and max(cur.asks) == FETCH_BATCH  # never more than limit + 1 fetched
    cur = Rows(MAX_CALL_ROWS)
    rows, many, late = fetch_bounded(cur.fetchmany, lambda b: b, MAX_CALL_ROWS, None)
    assert len(rows) == MAX_CALL_ROWS and many == 0 and not late  # exactly the limit: every row, compared
    assert more_rows_text(50) == "more than 50 rows"


def test_the_wall_clock_holds_all_the_fetches_of_a_call() -> None:
    cur = Rows(10 ** 9)
    rows, many, late = fetch_bounded(cur.fetchmany, lambda b: b, 10 ** 9, 0.0)  # a deadline long past
    assert late and many == 0 and len(cur.asks) == 1  # checked between batches: stopped after the first


class _Run:
    timeout_s = 3

    @staticmethod
    def table_names(side: str, key: tuple) -> str:
        return "%s.%s" % key


def _rp() -> effects.RPair:
    fn = Function("APP", "MAKE_ROWS", [Param("P_N", "NUMBER")], "RB_NUM_TAB")
    side = effects.Side(fn, list(fn.params), rows=True)
    rp = effects.RPair("make_rows", "function", effects.ROWS, side, side, inputs=[(0, 0)],
                       outputs=[("return", "return", "rows")])
    return rp


def _cap(rows: list | None = None, many: int = 0) -> Captured:
    got: dict[str, Any] = {"columns": [("N", "number")], "rows": rows or []}
    if many:
        got["too_many"] = many
    return Captured("SELECT ...", {"kind": "value", "outputs": {"return": got, "rows": dict(got)}})


def _judge(runs_by_tid: dict) -> dict:
    rp, run = _rp(), _Run()
    calls, runs = [], {}
    for tid, (s, t) in runs_by_tid.items():
        calls.append({"tid": tid, "origin": "edge", "values_from": "a fixed value of the tool", "values": [1]})
        for side, cp in (("source", s), ("target", t)):
            runs[(tid, side, 1)] = runs[(tid, side, 2)] = cp
    aside = effects.set_aside(rp, calls, runs, run)  # type: ignore[arg-type]
    for c in calls:
        effects._judge_call(rp, c, runs, aside, run, None)  # type: ignore[arg-type]
    rec: dict[str, Any] = {"kind": "function", "by_nature": effects._aside_record(aside)}
    effects._verdict(rec, rp, calls, 0.0, None)
    return rec


def test_both_sides_over_the_bound_is_not_compared_and_listed() -> None:
    rec = _judge({"e0": (_cap([[{"dec": "1"}]]), _cap([[{"dec": "1"}]])),
                  "e1": (_cap(many=MAX_CALL_ROWS), _cap(many=MAX_CALL_ROWS))})
    assert rec["outcomes"] == {"same": 1, effects.TOO_MANY_ROWS: 1} and rec["verdict"] == NO_DIFFERENCE
    assert rec[effects.TOO_MANY_FIELD] == {"calls": 1, "max_rows": MAX_CALL_ROWS, "why": "both sides returned more "
                                           "than 100000 rows, more than the tool reads of one call: not compared"}
    assert rec["reason"] == "1 call: 1 with the same results on both sides, 0 raised an error on both sides; 1 more " \
                            "not compared: both sides returned more than 100000 rows"
    e1 = [c for c in rec["calls"] if c["tid"] == "e1"][0]
    assert e1["source"]["return (rows)"] == "more than 100000 rows" and e1["too_many_rows"].startswith("both sides")
    assert effects.rows_log_text(rec) == " too_many_rows=1 calls (both sides more than 100000 rows)"
    only = _judge({"e1": (_cap(many=MAX_CALL_ROWS), _cap(many=MAX_CALL_ROWS))})
    assert only["verdict"] == CANNOT and only["reason"] == (
        "every call that could be compared returned more than 100000 rows on both sides, more than the tool reads "
        "of a call: not compared")


def test_one_side_over_the_bound_is_a_difference_in_the_number_of_rows() -> None:
    rec = _judge({"e0": (_cap(many=MAX_CALL_ROWS), _cap([[{"dec": str(i)}] for i in range(30)]))})
    assert rec["verdict"] == DIFFERENT and rec["outcomes"] == {"differs": 1}
    d = rec["calls"][0]["differences"]
    assert d == [{"what": "the number of returned rows", "name": "return", "source": "more than 100000 rows",
                  "target": "30 rows"}]
    assert report._difference(d[0]) == "the number of returned rows (return): source more than 100000 rows, " \
                                       "target 30 rows"
    assert effects.rows_log_text(rec) == " more_rows_one_side=1 calls"


def test_the_reports_state_the_calls_not_compared() -> None:
    rec = _judge({"e0": (_cap([[{"dec": "1"}]]), _cap([[{"dec": "1"}]])),
                  "e1": (_cap(many=MAX_CALL_ROWS), _cap(many=MAX_CALL_ROWS))})
    rec.update(name="make_rows", verdict_text="NO DIFFERENCE IN 1 CALLS", compared_by="rows", source="a", target="b")
    lines = report._effects({"effects": {}, "objects": [rec]})
    assert "### make_rows (function): NO DIFFERENCE IN 1 CALLS, 2 calls, 1 not compared (both sides returned more " \
           "than 100000 rows, more than the tool reads of one call: outcome too_many_rows)" in lines
    res = {"objects": [rec], "left_out": []}
    runner._summarise(res)
    assert res["summary"]["calls_not_compared_too_many_rows"] == 1


def test_the_postgresql_time_limit_names_the_limit_that_applied() -> None:
    from sqlverify.engines.postgres import PostgresEngine

    class Canceled(Exception):
        sqlstate = "57014"

    class Conn:
        closed = broken = False

        def execute(self, sql: str) -> Any:
            raise Canceled("canceling statement due to statement timeout")
    eng = PostgresEngine.__new__(PostgresEngine)
    eng.conn = Conn()
    assert eng._execute("SELECT 1").limit == "time limit (120 s)"  # a view read: the statement time limit
    eng.limit_in_force_s = 7  # inside a call's transaction (run_rolled_back, effects_begin)
    assert eng._execute("SELECT 1").limit == "time limit (7 s)"


def test_one_call_is_counted_in_the_singular() -> None:
    from sqlverify.functions import is_are
    assert is_are(1) == "is" and is_are(2) == "are"
