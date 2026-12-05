"""Repair run, changes 1 and 2: the values each function is called with, and the claim made for a function with no
difference (NO DIFFERENCE IN n CALLS, every call listed whatever the verdict).

The engines here are stubs that evaluate small functions written for these tests in Python, one per side, so that a
difference is known before the call is made."""
from __future__ import annotations

import datetime as dt
import decimal
import json
from typing import Any, Callable

from sqlverify.engines.base import Catalog, Function, Param, Result
from sqlverify.functions import (EDGE_DATE, EDGE_NUMBER, EDGE_TEXT, MIN_CALLS, FnPair, build_tuples,
                                 check_function, param_values)
from sqlverify.sources import compared_constants
from sqlverify.verdicts import DIFFERENT, ERROR1, NO_DIFFERENCE, UNDEFINED


class Stub:
    """An engine that 'calls' a Python function: call_sql writes the arguments as JSON, run_rolled_back reads them."""

    def __init__(self, engine: str, impl: Callable[..., Any] | None = None, rtype: str = "numeric") -> None:
        self.engine = engine
        self.dialect = engine
        self.impl = impl
        self.rtype = rtype
        self.statements: list[str] = []

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL " + json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.statements.append(sql)
        if not sql.startswith("CALL "):
            return Result()  # a read of call sites or columns: nothing
        try:
            v = self.impl(*json.loads(sql[5:]))
        except Exception as e:  # the stub function's own error is the call's error
            return Result(error="%s: %s" % (type(e).__name__, e))
        return Result([("r", self.rtype)], [[v]])

    def quote(self, n: str) -> str:
        return '"%s"' % n

    def qname(self, s: str, n: str) -> str:
        return "%s.%s" % (self.quote(s), self.quote(n))


def _pair(name: str, src_params: list[Param], tgt_params: list[Param], src_text: str = "", tgt_text: str = "",
          returns: tuple[str, str] = ("NUMBER", "numeric")) -> FnPair:
    return FnPair(name, Function("APP", name.upper(), src_params, returns[0], src_text),
                  Function("app", name, tgt_params, returns[1], tgt_text))


def _tuples(fp: FnPair, engine: str = "oracle") -> dict:
    return build_tuples(Stub(engine), Catalog(schemas=["APP"]), set(), fp, {})


def _ts(v: str | None) -> dt.datetime | None:
    return None if v is None else dt.datetime.strptime(v[3:].split(".")[0], "%Y-%m-%d %H:%M:%S")


def _num(v: Any) -> decimal.Decimal | None:
    return None if v is None else decimal.Decimal(v["dec"] if isinstance(v, dict) else str(v))


# ---------------------------------------------------------------- change 1: the values tried

def test_every_kind_gets_the_values_listed() -> None:
    params = [Param("p_date", "DATE"), Param("p_n", "NUMBER"), Param("p_text", "VARCHAR2")]
    pv = param_values(params, ["date", "number", "text"], [], [[], [], []], {})
    dates = [v for v, _ in pv[0]]
    nums = [_num(v) for v, _ in pv[1] if v is not None]
    texts = [v for v, _ in pv[2]]
    for v in ("TS:2021-06-15 13:45:30", "TS:2021-06-15 00:00:00", "TS:2021-01-31 00:00:00", "TS:2024-02-29 00:00:00",
              "TS:1850-06-15 00:00:00", "TS:2999-12-31 23:59:59"):
        assert v in dates, v  # a time of day, midnight, a month end, 29 February, before 1900, far in the future
    for v in ("0", "-1", "0.5", "2147483647", "123.4567890123456789012345678"):
        assert decimal.Decimal(v) in nums, v  # zero, a negative, a fraction, very large, many decimals
    assert "" in texts and " " in texts and "NOWHERE-ID" in texts
    assert any(isinstance(t, str) and len(t) >= 300 for t in texts)  # a long string
    assert any(isinstance(t, str) and t.endswith("   ") and t.strip() for t in texts)  # trailing blanks
    assert None in dates and None in [v for v, _ in pv[1]] and None in texts
    assert [lab for lab, _ in EDGE_DATE][0] == "a time of day" and len(EDGE_NUMBER) >= 6 and len(EDGE_TEXT) == 5


def test_constants_the_source_compares_with_are_read_on_both_sides() -> None:
    ora = ("FUNCTION f(p_flag VARCHAR2, p_n NUMBER) RETURN NUMBER IS BEGIN\n"
           "  -- p_flag = 'IN-A-COMMENT'\n"
           "  IF NVL(p_flag, 'N') = 'Y' THEN RETURN 1; END IF;\n"
           "  IF p_n IN (5, -2.5) THEN RETURN 2; END IF;\n"
           "  RETURN DECODE(p_flag, 'C', 3, 'D', 4, 0);\nEND;")
    pg = ("DECLARE v alias for $2; BEGIN IF $1 <> 'Z' AND v > 7 THEN RETURN 1; END IF;\n"
          "RETURN CASE p_flag WHEN 'A' THEN 1 WHEN 'B' THEN 2 END; END")
    assert compared_constants(ora, ["P_FLAG", "P_N"]) == [
        [("s", "N"), ("s", "Y"), ("s", "C"), ("s", "D")], [("n", "5"), ("n", "-2.5")]]
    assert compared_constants(pg, ["p_flag", "p_n"]) == [[("s", "Z"), ("s", "A"), ("s", "B")], [("n", "7")]]
    fp = _pair("f", [Param("P_FLAG", "VARCHAR2"), Param("P_N", "NUMBER")],
               [Param("p_flag", "varchar"), Param("p_n", "numeric")], ora, pg)
    tried = [t["values"] for t in _tuples(fp)["tuples"]]
    for flag in ("Y", "N", "C", "D", "Z", "A", "B"):
        assert any(t[0] == flag for t in tried), flag
    for n in ("5", "-2.5", "7", "6", "8", "4", "-3.5", "-1.5"):  # each constant, one below and one above
        assert any(t[1] is not None and _num(t[1]) == decimal.Decimal(n) for t in tried), n
    assert "IN-A-COMMENT" not in json.dumps(tried)


def test_null_in_each_position_singly_and_all_null_and_40_calls() -> None:
    # ten parameters: too many combinations for a grid, so one parameter at a time from the base tuple
    params = [Param("p_%d" % i, "NUMBER" if i % 2 else "VARCHAR2") for i in range(10)]
    fp = _pair("ten", params, [Param(p.name, "numeric" if i % 2 else "varchar") for i, p in enumerate(params)])
    tup = _tuples(fp)["tuples"]
    vals = [t["values"] for t in tup]
    assert len(vals) >= MIN_CALLS
    assert [None] * 10 in vals
    for i in range(10):  # NULL in this position only, the others from the base tuple
        assert any(x[i] is None and all(v is not None for j, v in enumerate(x) if j != i) for x in vals), i
    single0 = [x for x in vals if x[0] is None and None not in x[1:]][0]
    assert all(v != "" for v in single0[1:])  # without data the base tuple holds no empty string
    assert any(all(v == "" for v in x[0::2]) for x in vals)  # every text parameter an empty string at once


def test_the_limit_on_calls_leaves_no_parameter_without_null() -> None:
    # twelve number parameters, each compared with twelve constants: more values than MAX_CALLS tuples can hold
    names = ["P_%d" % i for i in range(12)]
    src = "BEGIN " + " ".join("IF %s = %d THEN NULL; END IF;" % (n, k) for n in names for k in range(100, 112)) + " END;"
    fp = _pair("many", [Param(n, "NUMBER") for n in names], [Param(n.lower(), "numeric") for n in names], src, "")
    vals = [t["values"] for t in _tuples(fp)["tuples"]]
    for i in range(12):
        assert any(x[i] is None and all(v is not None for j, v in enumerate(x) if j != i) for x in vals), i
        assert any(x[i] is not None and _num(x[i]) == decimal.Decimal("0.5") for x in vals), i


def test_a_one_parameter_function_gets_40_calls() -> None:
    for typ, pg in (("NUMBER", "numeric"), ("VARCHAR2", "varchar"), ("DATE", "timestamp")):
        fp = _pair("one", [Param("P_X", typ)], [Param("p_x", pg)])
        vals = [t["values"] for t in _tuples(fp)["tuples"]]
        assert len(vals) >= MIN_CALLS, typ
        assert len({json.dumps(v) for v in vals}) == len(vals)
    fp = _pair("flag", [Param("P_B", "BOOLEAN")], [Param("p_b", "boolean")])
    assert [t["values"] for t in _tuples(fp)["tuples"]] == [[None], [True], [False]]  # all its parameter allows


class DateStub(Stub):
    """Reads of the earliest and latest value of date columns return a date of year 1 (the data of the estate in
    which a calendar difference showed)."""

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        if sql.startswith("SELECT MIN("):
            return Result([("a", "date"), ("b", "date")], [["TS:0001-03-02 00:00:00", "TS:2022-01-25 00:00:00"]])
        return super().run_rolled_back(sql, timeout_s)


def test_a_date_parameter_still_gets_the_earliest_and_latest_date_of_the_data() -> None:
    from sqlverify.engines.base import Column, Table
    cat = Catalog(schemas=["APP"])
    cat.tables = {("app", "t"): Table("APP", "T", [Column("DATEDOC", "DATE")])}
    fp = _pair("daysbetween", [Param("P_DATE1", "DATE"), Param("P_DATE2", "DATE")],
               [Param("p_date1", "timestamptz"), Param("p_date2", "timestamptz")])
    tup = build_tuples(DateStub("oracle"), cat, {("app", "t")}, fp, {})
    vals = [t["values"] for t in tup["tuples"]]
    assert any(v[0] == "TS:0001-03-02 00:00:00" for v in vals) and any(v[1] == "TS:0001-03-02 00:00:00" for v in vals)


def test_a_one_parameter_function_gets_every_value_of_its_kind() -> None:
    fp = _pair("one", [Param("P_D", "DATE")], [Param("p_d", "timestamp")])
    vals = [t["values"][0] for t in _tuples(fp)["tuples"]]
    assert None in vals and "TS:2024-02-29 00:00:00" in vals and len(vals) == len(set(map(str, vals)))


# ---------------------------------------------------------------- the known cases, written here as stubs

def _addweeks_ora(d: str | None, w: Any) -> str | None:
    if d is None or w is None:
        return None  # Oracle: the date plus 7 * w days, time of day kept
    return "TS:" + (_ts(d) + dt.timedelta(days=7 * float(_num(w)))).isoformat(sep=" ")


def _addweeks_pg(d: str | None, w: Any) -> str | None:
    if d is None or w is None:
        return None  # the port: returns a date, so the time of day is lost
    return "D:" + (_ts(d) + dt.timedelta(days=7 * float(_num(w)))).date().isoformat()


def test_a_time_of_day_lost_on_one_side_is_found() -> None:
    fp = _pair("addweeks", [Param("P_DATE", "DATE"), Param("P_WEEKS", "NUMBER")],
               [Param("p_date", "timestamptz"), Param("p_weeks", "numeric")], returns=("DATE", "date"))
    tup = _tuples(fp)
    rec = check_function(Stub("oracle", _addweeks_ora, "timestamp(0)"), Stub("postgres", _addweeks_pg, "date"), fp,
                         tup, 5)
    assert rec["verdict"] == DIFFERENT, rec["reason"]
    assert len(rec["calls"]) == len(tup["tuples"]) >= MIN_CALLS


def test_two_empty_strings_are_tried_together() -> None:
    # Oracle reads '' as NULL, the port compares two empty strings as equal
    ora = lambda a, b: None if not a or not b else int(a == b)  # noqa: E731
    pg = lambda a, b: None if a is None or b is None else int(a == b)  # noqa: E731
    fp = _pair("ismember", [Param("P_A", "VARCHAR2"), Param("P_B", "VARCHAR2")],
               [Param("p_a", "varchar"), Param("p_b", "varchar")])
    tup = _tuples(fp)
    assert ["", ""] in [t["values"] for t in tup["tuples"]]
    rec = check_function(Stub("oracle", ora), Stub("postgres", pg), fp, tup, 5)
    assert rec["verdict"] == DIFFERENT
    assert any(c["values"] == ["", ""] and c["outcome"] == "differs" for c in rec["calls"])


def test_a_lookup_with_no_match_and_a_very_large_count() -> None:
    def ora(cur: str | None, n: Any) -> Any:
        if cur == "NOWHERE-ID":
            return None  # Oracle: no row, NULL
        if n is not None and _num(n) > 100000:
            raise ValueError("ORA-01841")  # the year leaves the range
        return 1

    def pg(cur: str | None, n: Any) -> Any:
        if cur == "NOWHERE-ID":
            raise LookupError("no conversion rate")  # the port raises
        return 1
    fp = _pair("rate", [Param("P_CUR_ID", "VARCHAR2"), Param("P_N", "NUMBER")],
               [Param("p_cur_id", "varchar"), Param("p_n", "numeric")])
    rec = check_function(Stub("oracle", ora), Stub("postgres", pg), fp, _tuples(fp), 5)
    assert rec["verdict"] == ERROR1
    one_sided = [c for c in rec["calls"] if c["outcome"] in ("error_source", "error_target")]
    assert any(c["values"][0] == "NOWHERE-ID" for c in one_sided)
    assert any(c["values"][1] is not None and _num(c["values"][1]) >= 1000000 for c in one_sided)


# ---------------------------------------------------------------- change 2: the claim, and the calls listed

def test_no_difference_is_claimed_for_the_calls_made_and_they_are_listed() -> None:
    same = lambda a, b: None if a is None or b is None else 1  # noqa: E731
    fp = _pair("same", [Param("P_A", "NUMBER"), Param("P_B", "NUMBER")], [Param("p_a", "numeric"),
                                                                          Param("p_b", "numeric")])
    tup = _tuples(fp)
    rec = check_function(Stub("oracle", same), Stub("postgres", same), fp, tup, 5)
    assert rec["verdict"] == NO_DIFFERENCE
    assert rec["verdict_text"] == "NO DIFFERENCE IN %d CALLS" % len(tup["tuples"])
    assert "SAME" not in rec["verdict_text"]
    assert len(rec["calls"]) == len(tup["tuples"])
    for c in rec["calls"]:
        assert set(c) >= {"tid", "origin", "values", "source_sql", "target_sql", "source", "target", "outcome"}
    # two calls per tuple per side, each in its own rolled-back transaction
    assert rec["calls_made"] == 4 * len(tup["tuples"])


def test_calls_are_listed_whatever_the_verdict() -> None:
    fp = _pair("clock", [Param("P_A", "NUMBER")], [Param("p_a", "numeric")])
    tick = iter(range(10 ** 6))
    rec = check_function(Stub("oracle", lambda a: next(tick)), Stub("postgres", lambda a: 1), fp, _tuples(fp), 5)
    assert rec["verdict"] == UNDEFINED
    assert len(rec["calls"]) == len(_tuples(fp)["tuples"])
