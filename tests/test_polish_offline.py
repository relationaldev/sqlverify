"""The phase 1 polish round, offline: a date that does not exist on one engine (Q1), a result longer than SQL returns
(Q2), keywords never read as routines of a package (Q3), narrowing notes only for a real narrowing (Q4), the reason
of a function left out for a SQL collection or object type (Q5), the origin of each call (Q6), differences that
arise only from an empty string (Q7) and the edges of the target's integer type (Q8). The engines and catalogs are
built here by hand."""
from __future__ import annotations

import json
from typing import Any

import pytest

from sqlverify import causes, functions, packages, plsql, report, runner
from sqlverify.engines.base import Catalog, Function, Package, Param, Result
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine
from sqlverify.functions import FnPair, build_tuples, judge, run_calls


def _fn(name: str, params: list, returns: str = "NUMBER", package: str = "", source: str = "") -> Function:
    fn = Function("APP", name, [p if isinstance(p, Param) else Param(*p) for p in params], returns, source, "plsql",
                  True, False, "", "function", package)
    fn.subprogram_id = 1  # type: ignore[attr-defined]
    return fn


def _pg(name: str, types: list[str], returns: str = "numeric") -> Function:
    return Function("app", name, [Param("p%d" % i, t, "IN", "pg_catalog." + t) for i, t in enumerate(types)],
                    returns, "select 1", "sql", True, False, "app." + name)


class _Side:
    """An engine that answers every call with one value (or what `answer` says), and, when `reads` is given, hands a
    date or timestamp back as `reads` says (`Engine.received`)."""

    def __init__(self, engine: str, reads: Any = None, answer: Any = None, too_long: int | None = None) -> None:
        self.engine = engine
        self.reads = reads
        self.answer = answer
        self.limit = too_long
        self.log: list[str] = []
        self.dialect = engine

    def fits(self, value: Any, param: Param) -> str:
        return ""

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL %s" % json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.log.append(sql)
        if self.answer is not None:
            return self.answer(sql)
        return Result([("r", "number")], [[{"dec": "2"}]])

    def reset_package_state(self) -> None:
        pass

    def received(self, value: Any, param: Param) -> tuple | None:
        if self.reads is None or not (isinstance(value, str) and value.startswith(("TS:", "D:"))):
            return None
        return ("value", self.reads(value))

    def return_too_long(self, error: str, fn: Function) -> int | None:
        return self.limit if "ORA-06502" in error else None

    def quote(self, n: str) -> str:
        return '"%s"' % n

    def qname(self, s: str, n: str) -> str:
        return '"%s"."%s"' % (s, n)


def _oracle_calendar(v: str) -> str:
    """Oracle's reading of a date: 5 to 14 October 1582 do not exist and are read as the 15th."""
    day = v[2:12] if v.startswith("D:") else v[3:13]
    rest = v[13:] if v.startswith("TS:") else " 00:00:00"
    if "1582-10-05" <= day <= "1582-10-14":
        return "TS:1582-10-15" + rest
    return "TS:%s%s" % (day, rest)


def _pg_date(v: str) -> str:
    """A PostgreSQL date: the day only."""
    return "D:" + (v[2:12] if v.startswith("D:") else v[3:13])


# ---------------------------------------------------------------- Q1: a date that does not exist on one engine

def test_q1_a_date_one_engine_reads_as_another_instant_is_not_passed_and_not_a_difference() -> None:
    src, tgt = _Side("oracle", reads=_oracle_calendar), _Side("postgres", reads=lambda v: v)
    fp = FnPair("cal.day_of", _fn("DAY_OF", [("p_day", "DATE")], package="CAL"), _pg("cal$day_of", ["timestamp"]))
    tuples = [{"tid": "e0", "origin": "edge", "values": ["TS:1582-10-10 00:00:00"]},
              {"tid": "e1", "origin": "edge", "values": ["TS:1582-10-04 00:00:00"]},
              {"tid": "e2", "origin": "edge", "values": ["TS:2021-06-15 13:45:30"]}]
    calls, unstable, made = run_calls(src, tgt, fp, tuples, 5)
    assert [c["outcome"] for c in calls] == ["same", "same", "not_fit"]
    (nf,) = calls[2]["not_fit"]
    assert nf["side"] == "source" and "1582-10-10 00:00:00 is read as 1582-10-15 00:00:00" in nf["why"]
    assert not [x for x in src.log + tgt.log if "1582-10-10" in x]  # never sent
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    assert rec["verdict"] == "NO DIFFERENCE IN n CALLS" and "1 more were not made" in rec["reason"]
    assert "narrowed" not in rec  # the port narrowed nothing: the source's calendar has no such day


def test_q1_a_time_of_day_a_target_date_drops_is_a_narrowing_of_the_target() -> None:
    src, tgt = _Side("oracle", reads=_oracle_calendar), _Side("postgres", reads=_pg_date)
    fp = FnPair("cal.day_of", _fn("DAY_OF", [("p_day", "DATE")], package="CAL"), _pg("cal$day_of", ["date"]))
    tuples = [{"tid": "e0", "origin": "edge", "values": ["TS:2021-06-15 13:45:30"]},
              {"tid": "e1", "origin": "edge", "values": ["TS:2021-06-15 00:00:00"]}]
    calls, unstable, _ = run_calls(src, tgt, fp, tuples, 5)
    assert [c["outcome"] for c in calls] == ["same", "not_fit"]
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    (n,) = rec["narrowed"]
    assert n["side"] == "target" and n["cannot_pass"] == ["a time of day (it keeps the day only)"]


def test_q1_the_engines_ask_the_server_once_per_type_and_literal() -> None:
    ora = OracleEngine.__new__(OracleEngine)
    sent: list[str] = []

    def answer(sql: str, timeout_s: int) -> Result:
        sent.append(sql)
        return Result([("d", "timestamp(0)")], [["TS:1582-10-15 00:00:00"]])
    ora.run_rolled_back = answer  # type: ignore[method-assign]
    p = Param("p_day", "DATE")
    assert ora.received("TS:1582-10-10 00:00:00", p) == ("value", "TS:1582-10-15 00:00:00")
    assert ora.received("TS:1582-10-10 00:00:00", p) == ("value", "TS:1582-10-15 00:00:00")
    assert sent == ["SELECT TO_DATE('1582-10-10 00:00:00', 'YYYY-MM-DD HH24:MI:SS') FROM dual"]
    assert ora.received({"dec": "1"}, Param("p", "NUMBER")) is None and ora.received("x", p) is None
    pg = PostgresEngine.__new__(PostgresEngine)
    pg.run_rolled_back = lambda sql, t: (sent.append(sql), Result([("d", "date")], [["D:2021-06-15"]]))[1]
    assert pg.received("TS:2021-06-15 13:45:30", Param("p", "date", "IN", "pg_catalog.date")) == (
        "value", "D:2021-06-15")
    assert sent[-1] == "SELECT CAST('2021-06-15 13:45:30' AS pg_catalog.date)"
    assert pg.received("TS:2021-06-15 13:45:30", Param("p", "text", "IN", "pg_catalog.text")) is None


def test_q1_the_calendar_cause_is_named_only_when_it_explains_every_difference() -> None:
    def rec(values: list) -> dict:
        calls = [{"tid": "e%d" % i, "values": [v], "outcome": "differs", "source": {"dec": "1"},
                  "target": {"dec": "2"}} for i, v in enumerate(values)]
        return {"kind": "function", "verdict": "DIFFERENT", "calls": calls,
                "evidence": {"differing_calls": calls[:5]}}
    assert causes.r_julian(rec(["TS:1000-01-01 00:00:00", "TS:0001-01-01 00:00:00"]), {})
    assert not causes.r_julian(rec(["TS:1000-01-01 00:00:00", "TS:2021-06-15 00:00:00"]), {})  # not every one
    assert not causes.r_julian(rec(["TS:1582-10-10 00:00:00"]), {})  # a day Oracle's calendar does not have
    one_sided = rec(["TS:1000-01-01 00:00:00"])
    one_sided["calls"][0]["target"] = {"error": "out of range"}
    assert not causes.r_julian(one_sided, {})


# ---------------------------------------------------------------- Q2: a result longer than SQL returns

LONG = "x" * 4500


def _long_sides(target_value: str, error: str) -> tuple:
    src = _Side("oracle", answer=lambda sql: Result(error=error), too_long=4000)
    tgt = _Side("postgres", answer=lambda sql: Result([("r", "text")], [[target_value]]))
    return src, tgt


def test_q2_a_result_longer_than_sql_returns_is_set_aside_and_the_function_cannot_be_told() -> None:
    err = ('ORA-06502: PL/SQL: value or conversion error: character string buffer too small '
           'ORA-06512: at "APP.F", line 4')
    src, tgt = _long_sides(LONG, err)
    fp = FnPair("f", _fn("F", [("p_n", "NUMBER")], "VARCHAR2"), _pg("f", ["numeric"], "text"))
    calls, unstable, _ = run_calls(src, tgt, fp, [{"tid": "e0", "origin": "edge", "values": [{"dec": "1"}]}], 5)
    assert calls[0]["outcome"] == "too_long"
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    assert rec["verdict"] == "CANNOT TELL"
    assert rec["reason"] == ("the source's result is longer than its SQL returns (at most 4000 bytes; the other side "
                             "returned 4500), so it was not compared")
    assert rec["calls"][0]["set_aside"] and rec["calls_set_aside"]["calls"] == 1
    # a short target value is no reason to set the call aside: an error on one side
    src, tgt = _long_sides("short", err)
    calls, unstable, _ = run_calls(src, tgt, fp, [{"tid": "e0", "origin": "edge", "values": [{"dec": "1"}]}], 5)
    assert judge({"notes": []}, fp, calls, unstable, 0.0)["verdict"] == "ERROR ON ONE SIDE"


def test_q2_with_other_calls_judged_the_long_one_is_set_aside() -> None:
    def ora(sql: str) -> Result:
        return Result(error="ORA-06502: buffer too small") if "5000" in sql else Result([("r", "varchar2")], [["ab"]])

    def pg(sql: str) -> Result:
        return Result([("r", "text")], [[LONG if "5000" in sql else "ab"]])
    src, tgt = _Side("oracle", answer=ora, too_long=4000), _Side("postgres", answer=pg)
    fp = FnPair("f", _fn("F", [("p_n", "NUMBER")], "VARCHAR2"), _pg("f", ["numeric"], "text"))
    calls, unstable, _ = run_calls(src, tgt, fp, [{"tid": "e0", "origin": "edge", "values": [{"dec": "5000"}]},
                                                  {"tid": "e1", "origin": "edge", "values": [{"dec": "2"}]}], 5)
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    assert rec["verdict"] == "NO DIFFERENCE IN n CALLS" and "1 more set aside: the source's result is longer" in \
        rec["reason"]


def test_q2_oracle_tells_a_size_error_at_the_return_from_one_inside_the_function() -> None:
    ora = OracleEngine.__new__(OracleEngine)
    src = "FUNCTION f(n NUMBER) RETURN VARCHAR2 IS\n  v VARCHAR2(10);\nBEGIN\n  v := RPAD('x', n);\n  RETURN v;\nEND;\n"
    fn = _fn("F", [("n", "NUMBER")], "VARCHAR2", source=src)
    msg = "ORA-06502: PL/SQL: value or conversion error: character string buffer too small ORA-06512: at \"APP.F\", "
    assert ora.return_too_long(msg + "line 5", fn) == 4000  # the RETURN
    assert ora.return_too_long(msg + "line 4", fn) is None  # the assignment: a real overflow inside
    assert ora.return_too_long(msg + "line 5", _fn("F", [], "NUMBER", source=src)) is None  # not a character result
    assert ora.return_too_long("ORA-06502: numeric overflow ORA-06512: at \"APP.F\", line 5", fn) is None
    assert ora.return_too_long(msg.replace("APP.F", "APP.OTHER") + "line 5", fn) is None  # raised in another unit
    pk_fn = _fn("G", [], "VARCHAR2", package="PKG")
    pk_fn.unit_text = ("PACKAGE BODY pkg AS\nFUNCTION g RETURN VARCHAR2 IS BEGIN\nRETURN RPAD('x', 5000, 'x');\n"
                       "END;\nEND;")
    assert ora.return_too_long(msg.replace("APP.F", "APP.PKG") + "line 3", pk_fn) == 4000


# ---------------------------------------------------------------- Q3: keywords are never routines of a package

SHAPES_SPEC = '''CREATE OR REPLACE PACKAGE kw AS
  -- a comment that names kw.writes and PACKAGE BODY kw AS
  TYPE t_list IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  FUNCTION pure_a(p_n NUMBER) RETURN NUMBER;
  FUNCTION pure_b(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION pure_c(p_n NUMBER) RETURN NUMBER;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER;
END kw;'''

SHAPES_BODY = '''CREATE OR REPLACE PACKAGE BODY kw AS
  /* PACKAGE BODY kw AS: a header in a comment */
  TYPE t_tab IS TABLE OF NUMBER;
  $IF DBMS_DB_VERSION.VER_LE_19 $THEN g_n NUMBER; $ELSE g_n NUMBER := 1; $END
  FUNCTION pure_a(p_n NUMBER) RETURN NUMBER IS
    l t_tab := t_tab(1, 2);
  BEGIN
    RETURN p_n + l.COUNT; -- kw.writes is named here only in a comment
  END pure_a;
  FUNCTION pure_b(p_s VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN UPPER(p_s) || 'kw.package';
  END pure_b;
  FUNCTION pure_c(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN kw.pure_a(p_n) * 2;
  END pure_c;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER IS
  BEGIN
    INSERT INTO items VALUES (p_n);
    RETURN p_n;
  END writes;
END kw;'''


def _kw_package(body: str = SHAPES_BODY) -> Package:
    pk = Package("APP", "KW", SHAPES_SPEC, body, "VALID", "VALID")
    for i, (n, ps, r) in enumerate([("PURE_A", [("p_n", "NUMBER")], "NUMBER"),
                                    ("PURE_B", [("p_s", "VARCHAR2")], "VARCHAR2"),
                                    ("PURE_C", [("p_n", "NUMBER")], "NUMBER"),
                                    ("WRITES", [("p_n", "NUMBER")], "NUMBER")], 1):
        f = _fn(n, ps, r, "KW")
        f.subprogram_id = i
        pk.routines.append(f)
    return pk


def _select_kw(pk: Package) -> dict:
    c = Catalog(schemas=["APP"])
    c.packages[pk.key] = pk
    c.units[pk.name.lower()] = pk.body
    c.tables[("app", "items")] = None
    tc = Catalog(schemas=["app"])
    tc.functions = [_pg("kw$" + n, ["numeric"]) for n in ("pure_a", "pure_c", "writes")] + [
        _pg("kw$pure_b", ["varchar"], "varchar")]
    sel = packages.select("oracle", "postgres", c, tc, ["app"], [], set(), "auto", None, set())
    return {r["name"]: r.get("left_out", "") for r in sel.rows}


KEYWORDS = ("KW.PACKAGE", "KW.BODY", "KW.AS", "KW.TABLE", "KW.IS", "KW.OF", "KW.NUMBER", "KW.KW", "KW.T_TAB")


def test_q3_a_package_text_with_headers_comments_qualified_names_and_types_is_read_without_keyword_calls() -> None:
    body = plsql.parse_body(SHAPES_BODY)
    assert body.problem == "" and [r.name for r in body.routines] == ["pure_a", "pure_b", "pure_c", "writes"]
    assert plsql.parse_spec(SHAPES_SPEC).problem == ""
    left = _select_kw(_kw_package())
    assert left["kw.pure_a"] == left["kw.pure_b"] == left["kw.pure_c"] == ""  # compared
    assert left["kw.writes"].startswith("changes data: source: INSERT")


def test_q3_when_a_body_cannot_be_split_only_routine_names_are_calls() -> None:
    broken = SHAPES_BODY.replace("  END writes;\nEND kw;", "")  # the last block is never closed
    assert plsql.parse_body(broken).problem
    pk = _kw_package(broken)
    c = Catalog(schemas=["APP"])
    c.packages[pk.key] = pk
    c.units["kw"] = pk.body
    reach = packages.Reach(c, {pk.key: packages.model(pk)}, set())
    assert reach.routine_names(pk.key) == {"pure_a", "pure_b", "pure_c", "writes"}
    node = ("own", pk.key, "pure_a", pk.body)  # judged by the whole body, as when its text cannot be told apart
    called = {e[2] for e in reach.edges(node) if isinstance(e, tuple) and e[0] == "r"}
    assert called == {"pure_a", "pure_b", "pure_c", "writes"}  # no keyword, type, variable or the package's name
    left = _select_kw(pk)
    for name in ("kw.pure_a", "kw.pure_b", "kw.pure_c", "kw.writes"):
        assert left[name].startswith("changes data") and not [k for k in KEYWORDS if k + " " in left[name]], left
        assert "could not be split into routines" in left[name]


def test_q3_conditional_compilation_between_declarations_hides_no_routine() -> None:
    body = plsql.parse_body("PACKAGE BODY p AS\n $IF $$X $THEN g NUMBER; $ELSE g NUMBER := 1; $END\n"
                            " FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END f;\nEND p;")
    assert body.problem == "" and [r.name for r in body.routines] == ["f"]
    spec = plsql.parse_spec("PACKAGE p AS\n $IF $$X $THEN c NUMBER; $END\n FUNCTION f RETURN NUMBER;\nEND p;")
    assert [r.name for r in spec.routines] == ["f"]


# ---------------------------------------------------------------- Q4: a note only for a real narrowing

def _refusing(engine: str, lo: int, hi: int) -> _Side:
    side = _Side(engine)

    def fits(value: Any, param: Param) -> str:
        d = float(value["dec"]) if isinstance(value, dict) else 0
        if d != int(d):
            return "a fraction"
        return "outside the range" if not lo <= d <= hi else ""
    side.fits = fits  # type: ignore[method-assign]
    return side


def test_q4_types_that_hold_the_same_integers_give_no_narrowing_note() -> None:
    src, tgt = _refusing("oracle", -2 ** 31, 2 ** 31 - 1), _refusing("postgres", -2 ** 31, 2 ** 31 - 1)
    fp = FnPair("f", _fn("F", [("p_n", "BINARY_INTEGER")]), _pg("f", ["integer"]))
    tuples = [{"tid": "e%d" % i, "origin": "edge", "values": [{"dec": v}]} for i, v in enumerate(
        ("1", "0.5", "2147483648", "-2147483649"))]
    calls, unstable, _ = run_calls(src, tgt, fp, tuples, 5)
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    assert rec["outcomes"]["not_fit"] == 3 and "narrowed" not in rec
    assert not [n for n in rec["notes"] if n.startswith("does not fit")]
    # a NUMBER that became integer: the target refuses what the source takes
    src = _refusing("oracle", -10 ** 40, 10 ** 40)
    src.fits = lambda value, param: ""  # type: ignore[method-assign]
    fp = FnPair("f", _fn("F", [("p_n", "NUMBER")]), _pg("f", ["integer"]))
    calls, unstable, _ = run_calls(src, tgt, fp, tuples, 5)
    (n,) = judge({"notes": []}, fp, calls, unstable, 0.0)["narrowed"]
    assert n["side"] == "target" and n["calls_not_made"] == 3


# ---------------------------------------------------------------- Q5: the reason for a SQL collection or object type

@pytest.mark.parametrize("ptype,start", [
    ("TABLE (NUM_LIST_T)", "a collection, not one value: NUM_LIST_T is a SQL collection type created with CREATE TYPE"),
    ("VARRAY (CODES_T)", "a collection, not one value: CODES_T is a SQL collection type created with CREATE TYPE"),
    ("OBJECT (ADDRESS_T)", "an object, not one value: ADDRESS_T is a SQL object type created with CREATE TYPE"),
    ("TABLE (PKG.T_TAB)", "a PL/SQL-only type: a collection declared in a package (parameter p"),
    ("PL/SQL TABLE (PKG.T_MAP)", "a PL/SQL-only type: a collection declared in a package"),
    ("PL/SQL RECORD (PKG.R_T)", "a PL/SQL-only type: a record declared in a package"),
])
def test_q5_a_schema_level_sql_type_is_not_called_pl_sql_only(ptype: str, start: str) -> None:
    fn = _fn("F", [("p", ptype)], "NUMBER", "PKG")
    types = {"NUM_LIST_T", "CODES_T", "ADDRESS_T"}
    assert packages.property_reason(fn, False, None, types).startswith(start)
    ret = _fn("F", [], ptype, "PKG")
    assert "the result" in packages.property_reason(ret, False, None, types)


# ---------------------------------------------------------------- Q6: the origin of each call

class _Reader(_Side):
    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        return Result([("x", "number")], [])


def test_q6_each_call_is_labelled_with_where_its_arguments_come_from() -> None:
    fp = FnPair("count_day", _fn("COUNT_DAY", [("p_day", "DATE")]), _pg("count_day", ["timestamp"]))
    got_origins: list[str] = []
    got = functions._derived(_Reader("oracle"), None, Catalog(schemas=["APP"]), {}, fp, ["date"], {},
                             {0: ["TS:2021-03-04 10:15:00", "D:2021-05-01"]}, ["TS:2021-01-01 00:00:00"], {},
                             got_origins)
    assert [(v[0], o) for (v, _), o in zip(got, got_origins)] == [
        ("TS:2021-03-04 10:15:00", functions.ORIGIN_DATA), ("TS:2021-03-04 00:00:00", functions.ORIGIN_DATA_DAY),
        ("TS:2021-05-01 00:00:00", functions.ORIGIN_DATA)]
    src = ("FUNCTION domain_of(p_addr VARCHAR2) RETURN VARCHAR2 IS BEGIN IF p_addr = 'none' THEN RETURN NULL; END IF;"
           " RETURN SUBSTR(p_addr, INSTR(p_addr, '@') + 1); END;")
    fp = FnPair("domain_of", _fn("DOMAIN_OF", [("p_addr", "VARCHAR2")], "VARCHAR2", source=src),
                _pg("domain_of", ["varchar"], "varchar"))
    out = build_tuples(_Reader("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Side("postgres"))
    by = {t["values"][0]: t["values_from"] for t in out["tuples"]}
    assert by["none"] == functions.ORIGIN_LITERAL  # a constant its source compares it with
    assert by["a@b"] == functions.ORIGIN_LITERAL  # built around a piece of text it searches for
    assert by[""] == by[None] == by["NOWHERE-ID"] == functions.ORIGIN_TOOL
    assert all(t.get("values_from") in functions.ORIGINS for t in out["tuples"])


def test_q6_the_reason_and_the_report_count_the_origins_truly() -> None:
    fp = FnPair("f", _fn("F", [("p_s", "VARCHAR2")], "VARCHAR2"), _pg("f", ["varchar"], "varchar"))
    rows = {"a@b": ["x", "y"], "TS": ["x", "y"], "d": ["x", "y"], "z": ["x", "x"]}
    calls = [{"tid": t, "origin": o, "values": [v], "values_from": vf, "source_sql": "", "target_sql": "",
              "source": {"kind": "value", "value": rows[k][0], "type": "varchar2"},
              "target": {"kind": "value", "value": rows[k][1], "type": "varchar"},
              "outcome": "differs" if rows[k][0] != rows[k][1] else "same"}
             for t, o, v, vf, k in (("e0", "derived", "a@b", functions.ORIGIN_LITERAL, "a@b"),
                                    ("e1", "derived", "TS:2021-01-01 00:00:00", functions.ORIGIN_DATA_DAY, "TS"),
                                    ("d0", "data", "d", functions.ORIGIN_DATA, "d"),
                                    ("e2", "edge", "z", functions.ORIGIN_TOOL, "z"))]
    rec = judge({"notes": []}, fp, calls, [], 0.0)
    assert rec["reason"] == ("3 of 4 calls differ (1 with arguments from the data, 1 from the data at midnight or "
                             "another time of day, 1 built around a literal of the function's text)")
    assert "values the verifier chose" not in rec["reason"]
    assert rec["ways"][0]["by_origin"] == {functions.ORIGIN_LITERAL: 1, functions.ORIGIN_DATA_DAY: 1,
                                           functions.ORIGIN_DATA: 1}
    assert rec["calls_by_origin"][functions.ORIGIN_TOOL] == 1
    md = report._calls(dict(rec, name="f", verdict_text="DIFFERENT"))
    assert "| call | built as | arguments | source | target | outcome | arguments from |" in md
    assert "| e1 | derived | 2021-01-01 00:00:00 | 'x' | 'y' | differs | from the data at midnight or another time " \
           "of day |" in md


# ---------------------------------------------------------------- Q7: differences only from an empty string

def _empty_calls(values: list) -> list:
    return [{"tid": "e%d" % i, "origin": "edge", "values": [v], "values_from": functions.ORIGIN_TOOL,
             "source_sql": "", "target_sql": "", "source": {"kind": "value", "value": None, "type": "varchar2"},
             "target": {"kind": "value", "value": "", "type": "varchar"}, "outcome": "differs"}
            for i, v in enumerate(values)]


def test_q7_a_function_that_differs_only_when_an_empty_string_is_passed_is_flagged_and_counted() -> None:
    fp = FnPair("f", _fn("F", [("p_s", "VARCHAR2")], "VARCHAR2"), _pg("f", ["varchar"], "varchar"))
    rec = judge({"notes": [], "empty_string_is_null_on": ["source"]}, fp, _empty_calls([""]), [], 0.0)
    assert rec["verdict"] == "DIFFERENT" and rec["differs_only_with_empty_string"] is True
    assert rec["reason"].endswith("; in the calls made, only calls that pass an empty string differ (''), which the "
                                  "source reads as NULL: the function received NULL there and '' on the target")
    other = judge({"notes": []}, fp, _empty_calls(["", "a"]), [], 0.0)
    assert "differs_only_with_empty_string" not in other and "empty string" not in other["reason"]
    res = {"objects": [dict(rec, kind="function", name="f"), dict(other, kind="function", name="g")],
           "left_out": []}
    runner._summarise(res)
    assert res["summary"]["differ_only_with_empty_string"] == 1


# ---------------------------------------------------------------- Q8: the edges of the target's integer type

def test_q8_the_smallest_and_largest_value_of_a_narrower_integer_type_are_passed() -> None:
    big = Param("p", "bigint", "IN", "pg_catalog.int8")
    assert functions.integer_edges(Param("p_n", "NUMBER"), big) == [
        ({"dec": "-9223372036854775808"}, "the smallest value of the target's bigint"),
        ({"dec": "9223372036854775807"}, "the largest value of the target's bigint")]
    assert functions.integer_edges(Param("p_n", "PLS_INTEGER"), Param("p", "integer", "IN", "pg_catalog.int4")) == []
    assert functions.integer_edges(Param("p_n", "BINARY_INTEGER"), big) == []  # the target is wider
    assert functions.integer_edges(Param("p_n", "NUMBER"), Param("p", "numeric", "IN", "pg_catalog.numeric")) == []
    small = Param("p", "smallint", "IN", "pg_catalog.int2")
    assert [v for v, _ in functions.integer_edges(Param("p_n", "NATURAL"), small)] == [{"dec": "32767"}]
    fp = FnPair("twice", _fn("TWICE", [("p_n", "NUMBER")]), _pg("twice", ["int8"]))
    fp.tgt.params[0].type = "bigint"
    out = build_tuples(_Reader("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Side("postgres"))
    edge = [t for t in out["tuples"] if t["values"] in ([{"dec": "-9223372036854775808"}],
                                                        [{"dec": "9223372036854775807"}])]
    assert len(edge) == 2 and {t["values_from"] for t in edge} == {functions.ORIGIN_TOOL}


# ---------------------------------------------------------------- Q9: package constants read as literals

GEO_SPEC = """PACKAGE geo AS
  g_dir_west CONSTANT VARCHAR2(1) := 'W';
  c_limit CONSTANT NUMBER DEFAULT -360.5;
  c_start CONSTANT DATE := DATE '2021-01-31';
  c_twice CONSTANT NUMBER := 2 * 3;
  g_mode VARCHAR2(1) := 'M';
  FUNCTION bearing(p_direction VARCHAR2, p_degree NUMBER) RETURN NUMBER;
END geo;"""
GEO_BODY = """PACKAGE BODY geo AS
  g_dir_south CONSTANT VARCHAR2(1) := 'S';
  FUNCTION bearing(p_direction VARCHAR2, p_degree NUMBER) RETURN NUMBER IS
    l NUMBER;
  BEGIN
    IF p_direction IN (g_dir_west, geo.g_dir_south) THEN -- g_twice in a comment
      l := 360 - p_degree;
    ELSIF p_degree > app.geo.c_limit AND INSTR(p_direction, other.c_sep) > 0 THEN
      l := 0;
    ELSE
      l := p_degree;
    END IF;
    RETURN l;
  END bearing;
END geo;"""


def test_q9_the_constants_a_package_declares_with_one_literal() -> None:
    assert plsql.constants(plsql.parse_spec(GEO_SPEC).decl_text) == {
        "g_dir_west": "'W'", "c_limit": "-360.5", "c_start": "'2021-01-31'"}  # not an expression, not a variable
    assert plsql.constants(plsql.parse_body(GEO_BODY).init_text) == {"g_dir_south": "'S'"}
    text = "IF p IN (g_dir_west, geo.g_dir_south) THEN x := 'g_dir_west'; END IF; -- g_dir_west"
    assert plsql.with_constants(text, {"g_dir_west": "'W'"}, {"geo.g_dir_south": "'S'"}) == \
        "IF p IN ('W', 'S') THEN x := 'g_dir_west'; END IF; -- g_dir_west"


def test_q9_a_parameter_compared_with_package_constants_is_given_their_values() -> None:
    other = Package("APP", "OTHER", "PACKAGE other AS c_sep CONSTANT VARCHAR2(1) := '#'; END other;", "",
                    "VALID", "")
    pk = Package("APP", "GEO", GEO_SPEC, GEO_BODY, "VALID", "VALID")
    pk.routines.append(_fn("BEARING", [("p_direction", "VARCHAR2"), ("p_degree", "NUMBER")], "NUMBER", "GEO"))
    c = Catalog(schemas=["APP"])
    for x in (pk, other):
        c.packages[x.key] = x
    c.units["geo"] = pk.body
    tc = Catalog(schemas=["app"])
    tc.functions = [Function("app", "geo$bearing", [Param("p0", "varchar", "IN", "pg_catalog.varchar"),
                                                    Param("p1", "bigint", "IN", "pg_catalog.int8")],
                             "numeric", "select 1", "sql", True, False, "x")]
    sel = packages.select("oracle", "postgres", c, tc, ["app"], [], set(), "auto", None, set())
    (fp,) = sel.eligible
    out = build_tuples(_Reader("oracle"), c, set(), fp, {}, _Side("postgres"))
    literal = {t["values"][0] for t in out["tuples"] if t["values_from"] == functions.ORIGIN_LITERAL}
    assert {"W", "S", "#"} <= literal  # compared with g_dir_west and geo.g_dir_south; searched for other.c_sep
    numbers = {json.dumps(t["values"][1]) for t in out["tuples"]}
    assert {'{"dec": "-360.5"}', '{"dec": "-361.5"}', '{"dec": "-359.5"}'} <= numbers  # a number as a literal would
    assert ["W", {"dec": "-9223372036854775808"}] in [t["values"] for t in out["tuples"]]
    assert "g_dir_west" in fp.src.source  # the text kept as written: only the literal rules read the values


def test_q9_a_standalone_function_naming_a_package_constant() -> None:
    from sqlverify.engines.base import Catalog as Cat
    pk = Package("APP", "GEO", GEO_SPEC, GEO_BODY, "VALID", "VALID")
    src_fn = _fn("HEADING", [("p_direction", "VARCHAR2")], "NUMBER",
                 source="FUNCTION heading(p_direction VARCHAR2) RETURN NUMBER IS BEGIN "
                        "IF p_direction = geo.g_dir_west THEN RETURN 1; END IF; RETURN 0; END;")
    c, tc = Cat(schemas=["APP"]), Cat(schemas=["app"])
    c.packages[pk.key] = pk
    c.functions = [src_fn]
    c.units["heading"] = src_fn.source
    tc.functions = [_pg("heading", ["varchar"])]
    eligible, left, _ = functions.select(_Side("oracle"), _Side("postgres"), c, tc)
    (fp,) = eligible
    consts = functions.compared_constants(functions.literal_text(fp.src), ["p_direction"])
    assert consts == [[("s", "W")]]
