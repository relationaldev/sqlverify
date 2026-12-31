"""The phase 1 fix round, offline: what is left out because it reaches code outside the application (default deny),
BOOLEAN, arguments that do not fit a parameter, the session time zone, packages whose specification does not
compile, and the values derived from a function's own text and from the days of the data. The catalogs and engines
are built here by hand."""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from sqlverify import builtins, cli, functions, packages, pg_builtins, plsql, report, sources
from sqlverify.endpoint import check_time_zone
from sqlverify.engines.base import Catalog, Function, Package, Param, Result
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine
from sqlverify.functions import FnPair, build_tuples, judge, run_calls


def _fn(name: str, params: list, returns: str = "NUMBER", package: str = "", sid: int = 1, source: str = "",
        schema: str = "APP") -> Function:
    fn = Function(schema, name, [p if isinstance(p, Param) else Param(*p) for p in params], returns, source, "plsql",
                  True, False, "", "function", package)
    fn.subprogram_id = sid  # type: ignore[attr-defined]
    return fn


def _pg(schema: str, name: str, types: list[str], returns: str = "numeric", source: str = "select 1") -> Function:
    return Function(schema, name, [Param("p%d" % i, t, "IN", "pg_catalog." + t) for i, t in enumerate(types)],
                    returns, source, "sql", True, False, "%s.%s" % (schema, name))


def _solo(stmt: str, decl: str = "", params: str = "p_n NUMBER", ptypes: tuple = (("p_n", "NUMBER"),),
          returns: str = "NUMBER") -> Package:
    body = "PACKAGE BODY solo AS FUNCTION g(%s) RETURN %s IS %s BEGIN %s END g; END solo;" % (params, returns, decl,
                                                                                            stmt)
    pk = Package("APP", "SOLO", "PACKAGE solo AS FUNCTION g(%s) RETURN %s; END solo;" % (params, returns), body,
                 "VALID", "VALID")
    pk.routines.append(_fn("G", list(ptypes), returns, "SOLO"))
    return pk


def _cat(*pks: Package, units: dict | None = None, supplied: builtins.Supplied | None = None) -> Catalog:
    c = Catalog(schemas=["APP"])
    for pk in pks:
        c.packages[pk.key] = pk
        if pk.body:
            c.units[pk.name.lower()] = pk.body
    c.units.update(units or {})
    c.supplied = supplied
    return c


def _left(scat: Catalog, target: Function | None = None, other: set = frozenset(), note: Any = None) -> dict:
    tc = Catalog(schemas=["app"])
    tc.functions = [target or _pg("app", "solo$g", ["numeric"])]
    sel = packages.select("oracle", "postgres", scat, tc, ["app"], [], set(), "auto", None, set(other),
                          boolean_note=note)
    rows = {r["name"]: r for r in sel.rows}
    return {n: r.get("left_out", "") for n, r in rows.items()}


# ---------------------------------------------------------------- D1: default deny

@pytest.mark.parametrize("stmt,decl,words", [
    ("ctx := DBMS_XMLSTORE.newContext('T'); RETURN DBMS_XMLSTORE.insertXML(ctx, 'x');", "ctx NUMBER;",
     ["whether it changes data is unknown", "DBMS_XMLSTORE.NEWCONTEXT", "Oracle-supplied package DBMS_XMLSTORE"]),
    ("RETURN SYS.DBMS_XMLSTORE.insertXML(1, 'x');", "", ["SYS.DBMS_XMLSTORE.INSERTXML"]),
    ("DBMS_LOB.WRITEAPPEND(c, 1, 'x'); RETURN 1;", "c CLOB;", ["DBMS_LOB.WRITEAPPEND"]),
    ("DBMS_SCHEDULER.RUN_JOB('J'); RETURN 1;", "", ["changes data: source: calls DBMS_SCHEDULER"]),
    ("RETURN TO_NUMBER(EXTRACTVALUE(x, 'document(\"OraDB:/APP/V\")/ROWSET'));", "x XMLTYPE;", ["holds an address (oradb)"]),
    ("RETURN remote_f@far_link(p_n);", "", ["REMOTE_F@FAR_LINK over a database link"]),
    ("SELECT COUNT(*) INTO v FROM items@far_link; RETURN v;", "v NUMBER;", ["ITEMS@FAR_LINK"]),
])
def test_d1_calls_outside_the_list_leave_the_function_out(stmt: str, decl: str, words: list) -> None:
    why = _left(_cat(_solo(stmt, decl)))["solo.g"]
    for w in words:
        assert w in why, why


@pytest.mark.parametrize("stmt,decl", [
    ("RETURN UTL_RAW.LENGTH(UTL_RAW.CAST_TO_RAW(p_n)) + DBMS_UTILITY.GET_HASH_VALUE('a', 1, 10);", ""),
    ("RETURN DBMS_LOB.GETLENGTH(TO_CLOB(p_n)) + LENGTH(DBMS_CRYPTO.HASH(UTL_RAW.CAST_TO_RAW('a'), 2));", ""),
    ("DBMS_OUTPUT.PUT_LINE('x'); RAISE_APPLICATION_ERROR(-20001, 'no'); RETURN 1;", ""),
    ("v := DBMS_RANDOM.VALUE; RETURN UTL_I18N.STRING_TO_RAW('a') || DBMS_ASSERT.ENQUOTE_NAME('a');", "v NUMBER;"),
])
def test_d1_calls_on_the_list_are_compared(stmt: str, decl: str) -> None:
    assert _left(_cat(_solo(stmt, decl)))["solo.g"] == ""


def test_d1_a_constant_of_a_listed_package_is_no_call_when_the_catalog_lists_its_routines() -> None:
    stmt = "RETURN LEAST(DBMS_LOB.LOBMAXSIZE, p_n);"
    assert "DBMS_LOB.LOBMAXSIZE" in _left(_cat(_solo(stmt)))["solo.g"]  # unknown: left out (the safe choice)
    sup = builtins.Supplied(known=True, users={"sys"}, packages={"dbms_lob": "SYS"},
                            routines={"dbms_lob": {"getlength", "writeappend", "substr"}})
    assert _left(_cat(_solo(stmt), supplied=sup))["solo.g"] == ""
    # with the catalog known, a name that is not an Oracle-supplied package is a variable or an alias
    assert _left(_cat(_solo("RETURN utl_rec.x;", "utl_rec t_rec;"), supplied=sup))["solo.g"] == ""


def test_d1_reached_through_private_routines_other_packages_synonyms_and_public_synonyms() -> None:
    body = ("PACKAGE BODY solo AS FUNCTION helper RETURN NUMBER IS BEGIN RETURN DBMS_XMLSTORE.insertXML(1, 'x'); "
            "END helper; FUNCTION g(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN helper; END g; END solo;")
    pk = _solo("RETURN 1;")
    pk.body = body
    assert "DBMS_XMLSTORE.INSERTXML" in _left(_cat(pk))["solo.g"]  # reached through the private routine HELPER
    sup = builtins.Supplied(known=True, users={"sys", "mdsys"}, packages={"dbms_xmlstore": "SYS"},
                            standalone={"area": "MDSYS.OGC_AREA"},
                            public={"xs": ("SYS", "DBMS_XMLSTORE", "PACKAGE", ""),
                                    "far": ("OTHER", "PKG", "PACKAGE", ""), "lnk": ("X", "Y", "", "LINK1")})
    why = _left(_cat(_solo("RETURN xs.insertXML(1, 'x');"), supplied=sup))["solo.g"]
    assert "XS.INSERTXML" in why and "SYS.DBMS_XMLSTORE" in why
    assert "MDSYS.OGC_AREA" in _left(_cat(_solo("RETURN area(p_n);"), supplied=sup))["solo.g"]
    assert _left(_cat(_solo("SELECT area INTO v FROM t; RETURN v;", "v NUMBER;"), supplied=sup))["solo.g"] == ""
    assert "not read" in _left(_cat(_solo("RETURN far.f(1);"), supplied=sup))["solo.g"]
    c = _cat(_solo("RETURN syn_f(1);"), supplied=sup)
    c.synonyms["syn_f"] = ("@LINK2", "F")
    assert "database link LINK2" in _left(c)["solo.g"]


def test_d1_a_package_whose_body_cannot_be_read_or_a_wrapped_unit_is_unknown() -> None:
    other = Package("APP", "OTHER", "PACKAGE other AS FUNCTION calc RETURN NUMBER; END other;", "", "VALID", "VALID")
    other.routines.append(_fn("CALC", [], "NUMBER", "OTHER"))
    why = _left(_cat(_solo("RETURN other.calc;"), other))["solo.g"]
    assert "the package body of OTHER cannot be read" in why, why
    wrapped_unit = "FUNCTION hidden wrapped\na000000\n367\nabcd\n"
    why = _left(_cat(_solo("RETURN hidden(p_n);"), units={"hidden": wrapped_unit}))["solo.g"]
    assert "calls HIDDEN (the text is wrapped" in why, why


class _Eng:
    def __init__(self, engine: str, boolean_note: str | None = None) -> None:
        self.engine = engine
        self.boolean_note = boolean_note


def test_d1_standalone_oracle_functions_follow_the_same_rule() -> None:
    src = "FUNCTION f(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN DBMS_XMLSTORE.insertXML(1, 'x'); END;"
    pure = "FUNCTION h(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN UTL_RAW.LENGTH(UTL_RAW.CAST_TO_RAW(p_n)); END;"
    scat = Catalog(schemas=["APP"])
    scat.functions = [_fn("F", [("p_n", "NUMBER")], source=src), _fn("H", [("p_n", "NUMBER")], source=pure)]
    scat.units = {"f": src, "h": pure}
    tcat = Catalog(schemas=["app"])
    tcat.functions = [_pg("app", "f", ["numeric"]), _pg("app", "h", ["numeric"])]
    tcat.units = {"f": "select 1", "h": "select 1"}
    eligible, left, _ = functions.select(_Eng("oracle"), _Eng("postgres"), scat, tcat)
    assert left["f"].startswith("whether it changes data is unknown: source: ") and "DBMS_XMLSTORE" in left["f"]
    assert [fp.name for fp in eligible] == ["h"]


def test_d1_postgres_routines_that_act_outside_the_rollback_leave_a_function_out() -> None:
    assert sources.direct_reasons("select dblink_exec('c', 'delete from t')", "postgres")
    assert sources.direct_reasons("select pg_advisory_lock(1)", "postgres")
    assert not sources.direct_reasons("select pg_advisory_xact_lock(1)", "postgres")


def test_d1_the_lists_are_stated_and_disjoint_from_the_effect_list() -> None:
    assert not set(builtins.PURE_PACKAGES) & set(builtins.EFFECT_PACKAGES)
    assert "dbms_xmlstore" not in builtins.PURE_PACKAGES and "dbms_xmlstore" not in builtins.PURE_ROUTINES
    assert "write" not in builtins.PURE_ROUTINES["dbms_lob"] and "encrypt" not in builtins.PURE_ROUTINES["dbms_crypto"]


# ---------------------------------------------------------------- D2: BOOLEAN

def test_d2_boolean_is_compared_when_sql_passes_it_and_left_out_with_the_version_otherwise() -> None:
    fn = _fn("G", [("p_on", "BOOLEAN"), ("p_s", "VARCHAR2")], "BOOLEAN", "PKG")
    assert packages.property_reason(fn, False, None) == ""
    note = "SQL passes BOOLEAN only from Oracle 23ai on, and this server (19.21.0.0.0) refused it (ORA-00904)"
    why = packages.property_reason(fn, False, note)
    assert why.startswith("a PL/SQL-only type on this server: BOOLEAN (parameter p_on)") and "19.21" in why
    # standalone functions follow the same rule
    scat, tcat = Catalog(schemas=["APP"]), Catalog(schemas=["app"])
    scat.functions = [_fn("B", [("p", "BOOLEAN")], "BOOLEAN")]
    scat.units = {"b": "x"}
    tcat.functions = [_pg("app", "b", ["boolean"], "boolean")]
    tcat.units = {"b": "select $1"}
    e, left, _ = functions.select(_Eng("oracle", note), _Eng("postgres"), scat, tcat)
    assert not e and "19.21" in left["b"]
    e, left, _ = functions.select(_Eng("oracle", None), _Eng("postgres"), scat, tcat)
    assert [fp.name for fp in e] == ["b"]


def test_d2_boolean_values_and_typed_nulls_are_written_for_oracle() -> None:
    eng = OracleEngine.__new__(OracleEngine)
    fn = _fn("G", [("p_on", "BOOLEAN"), ("p_s", "VARCHAR2")], "VARCHAR2", "PKG")
    fn.overload = "1"
    assert eng.call_sql(fn, [True, "a"]) == 'SELECT "APP"."PKG"."G"(TRUE, \'a\') FROM dual'
    assert eng.call_sql(fn, [None, None]).startswith('SELECT "APP"."PKG"."G"(CAST(NULL AS BOOLEAN), ')
    assert functions.param_values(fn.params, ["boolean", "text"], [], [[], []], {})[0] == [
        (None, "NULL"), (True, "true"), (False, "false")]


# ---------------------------------------------------------------- D3: arguments that do not fit

def test_d3_the_engines_say_which_values_fit_a_parameter() -> None:
    pg = PostgresEngine.__new__(PostgresEngine)
    big = Param("p", "bigint", "IN", "pg_catalog.int8")
    assert pg.fits({"dec": "0.5"}, big).startswith("a fraction")
    assert pg.fits({"dec": "12"}, big) == "" and pg.fits(None, big) == "" and pg.fits("12", big) == ""
    assert pg.fits({"dec": "9223372036854775808"}, big) == "outside the range of bigint"
    assert pg.fits({"dec": "2147483648"}, Param("p", "integer", "IN", "pg_catalog.int4")).startswith("outside")
    assert pg.fits(2.0, big).startswith("not written as a whole number")
    assert pg.fits("abc", Param("p", "numeric", "IN", "pg_catalog.numeric")).startswith("not a number")
    assert pg.fits({"dec": "0.5"}, Param("p", "text", "IN", "pg_catalog.text")) == ""
    ora = OracleEngine.__new__(OracleEngine)
    assert ora.fits({"dec": "0.5"}, Param("p", "PLS_INTEGER")).startswith("a fraction")
    assert ora.fits({"dec": "2147483648"}, Param("p", "BINARY_INTEGER")) == "outside the range of BINARY_INTEGER"
    assert ora.fits({"dec": "0.5"}, Param("p", "NUMBER")) == ""


class _Side:
    def __init__(self, engine: str, refuse_fraction: bool = False) -> None:
        self.engine = engine
        self.refuse = refuse_fraction
        self.log: list[str] = []

    def fits(self, value: Any, param: Param) -> str:
        if self.refuse and isinstance(value, dict) and "." in value.get("dec", ""):
            return "a fraction (bigint holds whole numbers only)"
        return ""

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL %s" % json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.log.append(sql)
        return Result([("r", "number")], [[{"dec": "2"}]])

    def reset_package_state(self) -> None:
        pass


def test_d3_a_call_whose_argument_does_not_fit_is_not_made_and_not_a_difference() -> None:
    src, tgt = _Side("oracle"), _Side("postgres", refuse_fraction=True)
    fp = FnPair("pkg.twice", _fn("TWICE", [("p_n", "NUMBER")], package="PKG"),
                Function("pkg", "twice", [Param("p_n", "bigint", "IN", "pg_catalog.int8")], "numeric"))
    tuples = [{"tid": "e0", "origin": "edge", "values": [{"dec": "1"}]},
              {"tid": "e1", "origin": "edge", "values": [{"dec": "0.5"}]}]
    calls, unstable, made = run_calls(src, tgt, fp, tuples, 5)
    assert [c["outcome"] for c in calls] == ["same", "not_fit"] and made == 4
    assert not [x for x in tgt.log + src.log if "0.5" in x]  # never sent to either side
    rec = judge({"notes": []}, fp, calls, unstable, 0.0)
    assert rec["verdict"] == "NO DIFFERENCE IN n CALLS" and "1 more was not made" in rec["reason"]
    (n,) = rec["narrowed"]
    assert n["side"] == "target" and n["source_type"] == "NUMBER" and n["target_type"] == "bigint"
    assert "so a fraction (bigint holds whole numbers only) cannot be passed to the target" in n["note"]
    md = report.markdown(_res([dict(rec, name="pkg.twice", kind="function", source="s", target="t",
                                    returns=["NUMBER", "numeric"])], narrowed=[dict(n, function="pkg.twice")]))
    assert "## Arguments that do not fit a parameter (1 functions)" in md
    assert "| pkg.twice | function | NO DIFFERENCE IN 1 CALLS |" in md and "| e1 | edge | 0.5 | not called |" in md
    # every call not fitting: nothing to compare
    rec = judge({"notes": []}, fp, [c for c in calls if c["outcome"] == "not_fit"], [], 0.0)
    assert rec["verdict"] == "CANNOT TELL" and "does not fit" in rec["reason"]


def _res(objects: list, narrowed: list | None = None, zone: str = "UTC") -> dict:
    return {"tool": {"version": "x"}, "started": "s", "finished": "f", "seconds": 1, "settings": {"time_zone": zone},
            "source": {"endpoint": "oracle://a@h:1/s", "version": "v", "session": {
                "session_time_zone": zone, "database_time_zone": "+00:00", "clock_offset": "+00:00"}},
            "target": {"endpoint": "postgres://a@h:1/d", "version": "v", "session": {"session_time_zone": zone}},
            "rows": {"mode": "verified", "summary": {}, "tables": []}, "objects": objects, "left_out": [],
            "narrowed_parameters": narrowed or [],
            "summary": {"verdicts": {}, "left_out": {}, "differ": 0, "same_with_type_change": 0}, "exit_code": 0}


# ---------------------------------------------------------------- D4: the session time zone

def test_d4_the_time_zone_option_is_checked_and_recorded() -> None:
    assert check_time_zone("utc") == "UTC" and check_time_zone("+05:30") == "+05:30"
    assert check_time_zone("Europe/Paris") == "Europe/Paris"
    for bad in ("+15:00", "Nowhere/Land", "05:00; drop", ""):
        with pytest.raises(ValueError):
            check_time_zone(bad)
    md = report.markdown(_res([], zone="-05:00"))
    assert "| session time zone | -05:00 (set on both sides); source reports -05:00; database time zone +00:00" in md
    assert "target reports -05:00 |" in md


def test_d4_a_time_zone_that_cannot_be_used_stops_the_run(tmp_path: Any, capsys: pytest.CaptureFixture) -> None:
    code = cli.main(["--source", "oracle://A@127.0.0.1:1/S", "--target", "postgresql://a@127.0.0.1:1/d",
                     "--time-zone", "Nowhere/Land", "--out", str(tmp_path)])
    assert code == 2 and "unknown time zone" in capsys.readouterr().err


# ---------------------------------------------------------------- D5 and D6: a specification that does not compile

BAD_SPEC = """PACKAGE bad AS
  FUNCTION ok_first(p_n NUMBER) RETURN NUMBER;
  FUNCTION wrong(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n; END wrong;
  FUNCTION ok_last(p_s VARCHAR2) RETURN VARCHAR2;
END bad;"""


def test_d6_a_specification_is_read_as_declarations_and_its_problem_named_as_such() -> None:
    sp = plsql.parse_spec(BAD_SPEC)
    assert [r.name for r in sp.routines] == ["ok_first", "wrong", "ok_last"]
    assert "the declaration of the function wrong in the specification is followed by IS" in sp.problem
    assert "BEGIN" not in sp.problem
    sp = plsql.parse_spec("PACKAGE bad AS\n  FUNCTION f(p NUMBER) RETURN NUMBER IS\n  FUNCTION g RETURN NUMBER;\nEND;")
    assert [r.name for r in sp.routines] == ["f", "g"] and "BEGIN" not in sp.problem
    assert not plsql.parse_spec("PACKAGE ok AS FUNCTION f RETURN NUMBER; END ok;").problem


def test_d5_every_function_of_a_package_whose_specification_does_not_compile_is_listed() -> None:
    pk = Package("APP", "BAD", BAD_SPEC, "", "INVALID", "")
    rows = _left(_cat(pk))
    for n in ("bad.ok_first", "bad.wrong", "bad.ok_last"):
        assert rows[n].startswith("not valid on the source (the package specification does not compile there)")
    pk = Package("APP", "WORSE", "PACKAGE worse AS FUNCTION (;", "", "INVALID", "")
    rows = _left(_cat(pk))
    assert rows["worse.*"].startswith("not valid on the source") and "no routine could be read" in rows["worse.*"]


# ---------------------------------------------------------------- D7 and D8: derived values

def test_d7_pieces_of_text_the_source_searches_for() -> None:
    src = ("v := SUBSTR(p_addr, INSTR(p_addr, '@') + 1); IF p_addr LIKE '%.org' THEN RETURN 'Y'; END IF; "
           "RETURN REPLACE(v, '-', '_');")
    assert sources.search_literals(src) == ["@", ".org", "-", "_"]
    assert sources.search_literals("RETURN 'Y';") == []
    assert sources.wrappings("INSTR(p_text, '<' || p_tag || '>') + INSTR(p_text, '</' || p_tag || '>')",
                             ["p_text", "p_tag"]) == [[], [("<", ">"), ("</", ">")]]


class _Reader(_Side):
    dialect = "oracle"

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        return Result([("x", "number")], [])

    def quote(self, n: str) -> str:
        return '"%s"' % n

    def qname(self, s: str, n: str) -> str:
        return '"%s"."%s"' % (s, n)


def test_d7_values_around_the_literals_and_wrapped_pairs_are_called_within_a_bound() -> None:
    src = ("FUNCTION inner_of(p_text VARCHAR2, p_tag VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN "
           "SUBSTR(p_text, INSTR(p_text, '<' || p_tag || '>'), INSTR(p_text, '</' || p_tag || '>')) || "
           "SUBSTR(p_text, INSTR(p_text, '@')); END;")
    fp = FnPair("inner_of", _fn("INNER_OF", [("p_text", "VARCHAR2"), ("p_tag", "VARCHAR2")], "VARCHAR2",
                                source=src), _pg("app", "inner_of", ["varchar", "varchar"], "varchar"))
    out = build_tuples(_Reader("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Side("postgres"))
    derived = [t["values"] for t in out["tuples"] if t["origin"] == "derived"]
    assert 0 < len(derived) <= functions.MAX_DERIVED
    assert ["<b>no</b>", "b"] in derived and ["<b>", "b"] in derived
    texts = {v[0] for v in derived}
    assert {"@", "a@", "@a", "a@b", "a@b@c"} <= texts
    again = build_tuples(_Reader("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Side("postgres"))
    assert [t["values"] for t in again["tuples"]] == [t["values"] for t in out["tuples"]]  # deterministic


def test_d8_days_of_the_data_at_midnight_and_with_a_time_of_day() -> None:
    fp = FnPair("count_day", _fn("COUNT_DAY", [("p_day", "DATE")]), _pg("app", "count_day", ["timestamp"]))
    got = functions._derived(_Reader("oracle"), None, Catalog(schemas=["APP"]), {}, fp, ["date"], {},
                             {0: ["TS:2021-03-04 10:15:00", "TS:2022-11-30 07:45:30"]}, [None], {})
    vals = [v[0] for v, _ in got]
    assert vals == ["TS:2021-03-04 10:15:00", "TS:2021-03-04 00:00:00", "TS:2022-11-30 07:45:30",
                    "TS:2022-11-30 00:00:00"]
    got = functions._derived(_Reader("oracle"), None, Catalog(schemas=["APP"]), {}, fp, ["date"], {},
                             {0: ["D:2021-03-04", "TS:2021-05-01 00:00:00"]}, [None], {})
    vals = [v[0] for v, _ in got]
    assert vals == ["TS:2021-03-04 00:00:00", "TS:2021-05-01 00:00:00", "TS:2021-03-04 12:30:00"]


# ---------------------------------------------------------------- 0.4.1: what the account cannot see is not taken for
# nothing. The catalog as ALL_DEPENDENCIES, ALL_OBJECTS and ALL_SOURCE show it to an account that may only execute

def _seen(units: dict, refs: dict, objects: dict, views: dict | None = None, own: bool = False, **more: Any) -> Catalog:
    """units: function name -> text seen; refs: (name, type) -> [(name, type)] of APP; objects: name -> types seen."""
    cat = _cat(units={n.lower(): t for n, t in units.items()})
    un = builtins.Unread(read={"APP"}, maintained=set(builtins.MAINTAINED) | {"SYS"}, whole={"APP"} if own else set())
    un.refs = {("APP", n, t): [("APP", a, b, "") for a, b in rs] for (n, t), rs in refs.items()}
    un.objects = {("APP", n): {t: "VALID" for t in ts} for n, ts in objects.items()}
    un.texts = {("APP", n, "FUNCTION"): t for n, t in units.items()}
    for n, text in (views or {}).items():
        cat.views[("app", n.lower())] = type("V", (), {"schema": "APP", "name": n, "text": text, "kind": "view"})()
        un.texts[("APP", n, "VIEW")] = text
    for k, v in more.items():
        setattr(un, k, v)
    cat.unread = un
    return cat


def _reasons_of(cat: Catalog, name: str) -> list[str]:
    return sources.closure(cat, "oracle", builtins.unit_reasons(cat))[name]


@pytest.mark.parametrize("call,ref,seen,words", [
    ("log_access('x')", ("LOG_ACCESS", "PROCEDURE"), {}, "the procedure APP.LOG_ACCESS, whose text this account"),
    ("helper", ("HELPER", "FUNCTION"), {}, "the function APP.HELPER, whose text this account cannot see"),
    ("helper", ("HELPER", "FUNCTION"), {"HELPER": ["FUNCTION"]}, "whose text this account cannot see"),
    ("pkg.log('x')", ("PKG", "PACKAGE"), {}, "calls APP.PKG, which this account cannot see"),
    ("x := pkg.c_rate", ("PKG", "PACKAGE"), {"PKG": ["PACKAGE"]}, "cannot see whether it has a body, nor its text"),
    ("syn_log('x')", ("SYN_LOG", "SYNONYM"), {}, "the synonym APP.SYN_LOG, of which this account cannot see"),
    ("select max(a) into x from v_hidden", ("V_HIDDEN", "VIEW"), {}, "the view APP.V_HIDDEN, whose text"),
    ("x := t_point(1).norm()", ("T_POINT", "TYPE"), {}, "calls APP.T_POINT, which this account cannot see"),
    ("select op_x(a) into x from t", ("OP_X", "OPERATOR"), {"OP_X": ["OPERATOR"]}, "whose code this version does not"),
    ("select max(a) into x from t_hidden", ("T_HIDDEN", "TABLE"), {}, "reads the table APP.T_HIDDEN, which this"),
    ("select max(o.x) into x from t", ("T_POINT", "TYPE"), {}, "calls APP.T_POINT, which this account cannot see"),
])
def test_what_the_account_cannot_see_leaves_the_function_out(call: str, ref: tuple, seen: dict, words: str) -> None:
    text = "FUNCTION f(p NUMBER) RETURN NUMBER IS BEGIN %s; RETURN p; END;" % call
    cat = _seen({"F": text}, {("F", "FUNCTION"): [ref]}, {"F": ["FUNCTION"], "T": ["TABLE"], **seen})
    got = _reasons_of(cat, "f")
    assert any(words in r for r in got), got


def test_what_the_account_sees_is_followed_and_nothing_more_is_refused() -> None:
    texts = {"F": "FUNCTION f(p NUMBER) RETURN NUMBER IS v t_list; BEGIN SELECT MAX(a) INTO x FROM t; RETURN h(p); END;",
             "H": "FUNCTION h(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;"}
    refs = {("F", "FUNCTION"): [("H", "FUNCTION"), ("T", "TABLE"), ("T_LIST", "TYPE")], ("H", "FUNCTION"): []}
    refs[("H", "FUNCTION")].append(("T", "TABLE"))
    cat = _seen(texts, refs, {"F": ["FUNCTION"], "H": ["FUNCTION"], "T": ["TABLE"], "T_LIST": ["TYPE"]},
                methods={("APP", "T_LIST"): 0})
    assert _reasons_of(cat, "f") == []


def test_in_its_own_schema_a_package_without_a_body_is_known_to_have_none() -> None:
    text = "FUNCTION f(p NUMBER) RETURN NUMBER IS BEGIN RETURN p * pkg.c_rate; END;"
    args = ({"F": text}, {("F", "FUNCTION"): [("PKG", "PACKAGE")]}, {"F": ["FUNCTION"], "PKG": ["PACKAGE"]})
    assert _reasons_of(_seen(*args, own=True), "f") == []
    assert _reasons_of(_seen(*args), "f")


def _bodied(inner: str, found: list | None, **more: Any) -> tuple[Catalog, list]:
    """F calls a method of the type TB, whose body is `inner`: the text is seen, and ALL_DEPENDENCIES shows nothing of
    the body, as to an account with EXECUTE and DEBUG on TB. found: the rows of DBA_OBJECTS; None: it cannot be read."""
    from sqlverify.engines.base import Result
    from sqlverify.engines.oracle import OracleEngine
    f = "FUNCTION f RETURN NUMBER IS BEGIN RETURN tb(1).m(); END;"
    spec = "TYPE tb AS OBJECT (a NUMBER, MEMBER FUNCTION m RETURN NUMBER)"
    body = "TYPE BODY tb AS MEMBER FUNCTION m RETURN NUMBER IS n NUMBER; BEGIN %s RETURN 1; END; END;" % inner
    cat = _seen({"F": f}, {("F", "FUNCTION"): [("TB", "TYPE")]}, {"F": ["FUNCTION"], "TB": ["TYPE", "TYPE BODY"]},
                methods={("APP", "TB"): 1}, **more)
    cat.supplied = builtins.Supplied(known=True, users={"sys"}, others={"oth"})
    cat.units["tb"] = spec + "\n" + body
    cat.unread.texts.update({("APP", "TB", "TYPE"): spec, ("APP", "TB", "TYPE BODY"): body})
    eng, asked = object.__new__(OracleEngine), []

    def run(sql: str, *a: Any, **k: Any) -> Result:
        asked.append(sql)
        return Result(error="ORA-00942") if found is None else Result(
            rows=[[1]] if "COUNT(*)" in sql else [list(x) for x in found])
    eng.run = run  # type: ignore[method-assign]
    eng._bodies(cat.unread)
    return cat, asked


HID, FAR = ("APP", "HID", "FUNCTION"), ("OTH", "FAR", "FUNCTION")


@pytest.mark.parametrize("inner,found,words", [
    ("n := hid('x');", [HID], "the function APP.HID, whose text this account cannot see"),
    ("n := hid;", [HID], "the function APP.HID, whose text"), ("n := app.hid('x');", [HID], "the function APP.HID"),
    ('n := "HID"(1);', [HID], "the function APP.HID"), ("SELECT hid(1) INTO n FROM dual;", [HID], "APP.HID"),
    ("SELECT a INTO n FROM hidv;", [("APP", "HIDV", "VIEW")], "the view APP.HIDV, whose text"),
    ("n := hidk.v;", [("APP", "HIDK", "PACKAGE")], "calls APP.HIDK, which this account cannot see"),
    ("n := oth.far(1);", [FAR], "calls OTH.FAR in the schema OTH, which is not read"),
    ("n := syn(1);", [("APP", "SYN", "SYNONYM")], "the synonym APP.SYN, of which this account cannot see"),
    ("n := pub(1);", [("PUBLIC", "PUB", "SYNONYM")], "the synonym PUBLIC.PUB, of which this account"),
    ("n := 2;", None, "cannot see what it uses (GRANT DEBUG ANY PROCEDURE ON SCHEMA APP, or GRANT READ ON "
                      "SYS.DBA_OBJECTS, shows it)"),
])
def test_what_a_body_uses_is_asked_of_every_object_when_the_dependencies_are_not_shown(
        inner: str, found: list | None, words: str) -> None:
    got = _reasons_of(_bodied(inner, found)[0], "f")
    assert any(words in r for r in got), got


def test_a_body_that_names_nothing_hidden_is_followed() -> None:
    assert _reasons_of(_bodied("n := 2;", [])[0], "f") == []
    far = [("OTH", "N", "FUNCTION"), ("APP", "S", "SEQUENCE")]  # another schema's N is not what a bare n names
    assert _reasons_of(_bodied("n := UPPER(2);", far)[0], "f") == []


@pytest.mark.parametrize("own", [True, False])
def test_a_body_that_does_not_compile_is_unknown_and_one_that_waits_to_be_compiled_is_not(own: bool) -> None:
    key = ("APP", "TB", "TYPE BODY")
    for errors in (set(), {key}):
        cat = _bodied("n := nosuch(1);", [], own=own, errors=errors)[0]
        cat.unread.objects[("APP", "TB")]["TYPE BODY"] = "INVALID"
        got = _reasons_of(cat, "f")
        assert any("is not valid" in r for r in got) == (not own or bool(errors)), (own, errors, got)


def test_a_package_of_oracle_that_the_account_may_not_execute_is_still_a_package() -> None:
    """HID may run DBMS_PIPE and the reading account may not, so no view shows it the package."""
    from sqlverify.engines.base import Result
    from sqlverify.engines.oracle import OracleEngine
    rows = {"all_dependencies": [["APP", "F", "FUNCTION", "PUBLIC", "DBMS_PIPE", "SYNONYM", None],
                                 ["APP", "G", "FUNCTION", "SYS", "DBMS_ALERT", "PACKAGE", None]],
            "all_synonyms": [["PUBLIC", "DBMS_PIPE", "SYS", "DBMS_PIPE", None]], "FROM sys.dual": [["APP"]],
            "session_privs": [[0]]}
    eng = object.__new__(OracleEngine)
    eng.run = lambda sql, *a, **k: Result(  # type: ignore[method-assign]
        rows=next((v for n, v in rows.items() if n in sql), []))
    cat = _cat(units={"f": "FUNCTION f RETURN NUMBER IS n NUMBER; BEGIN n := dbms_pipe.send_message('x'); RETURN 1; END;",
                      "g": "FUNCTION g RETURN NUMBER IS BEGIN sys.dbms_alert.signal('x', 'y'); RETURN 1; END;"})
    cat.supplied = builtins.Supplied(known=True, users={"sys"})
    eng._unread(cat, "('APP')", {("APP", n.upper(), "FUNCTION"): [t] for n, t in cat.units.items()})
    assert any("DBMS_PIPE, an Oracle package whose calls act outside" in r for r in _reasons_of(cat, "f"))
    assert any("DBMS_ALERT, an Oracle package whose calls act outside" in r for r in _reasons_of(cat, "g"))


@pytest.mark.parametrize("seen, left", [(None, True), (1, True), (0, False)])
def test_a_function_that_sql_calls_without_a_noted_dependency_is_asked_for_by_its_name(seen: int | None, left: bool) -> None:
    """ORA_IS_COLUMN_AUTHORIZED(c) in a query runs the application's function of that name, and ALL_DEPENDENCIES says nothing."""
    eng = object.__new__(OracleEngine)
    eng.run = lambda sql, *a, **k: Result(  # type: ignore[method-assign]
        error="ORA-00942" if seen is None else None, rows=[[seen]]) if "sys.dba_objects" in sql else Result(rows=[])
    cat = _cat(units={"f": "FUNCTION f RETURN NUMBER IS v NUMBER; BEGIN SELECT ora_is_column_authorized(c) INTO v FROM t; RETURN v; END;",
                      "g": "FUNCTION g RETURN NUMBER IS v NUMBER; BEGIN SELECT UPPER(c) INTO v FROM t; RETURN v; END;"})
    eng._outside(cat, "('APP')")
    assert any("ORA_IS_COLUMN_AUTHORIZED" in r for r in _reasons_of(cat, "f")) is left and _reasons_of(cat, "g") == []


def test_a_view_that_runs_what_must_not_run_is_not_read_nor_the_function_that_reads_it() -> None:
    w = "FUNCTION w(p NUMBER) RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN INSERT INTO l VALUES (p); COMMIT; END;"
    texts = {"W": w, "F": "FUNCTION f RETURN NUMBER IS BEGIN SELECT MAX(a) INTO x FROM v_on; RETURN x; END;",
             "G": "FUNCTION g RETURN NUMBER IS BEGIN SELECT MAX(a) INTO x FROM v_ok; RETURN x; END;"}
    refs = {("F", "FUNCTION"): [("V_ON", "VIEW")], ("G", "FUNCTION"): [("V_OK", "VIEW")], ("W", "FUNCTION"): [],
            ("V_W", "VIEW"): [("W", "FUNCTION")], ("V_ON", "VIEW"): [("V_W", "VIEW")], ("V_OK", "VIEW"): [("T", "TABLE")]}
    cat = _seen(texts, refs, {**{n: ["FUNCTION"] for n in texts}, "T": ["TABLE"], "V_W": ["VIEW"], "V_ON": ["VIEW"],
                              "V_OK": ["VIEW"]},
                views={"V_W": "SELECT w(a) a FROM t", "V_ON": "SELECT a FROM v_w", "V_OK": "SELECT a FROM t"}, own=True)
    bad = packages.views_that_run(cat)
    assert set(bad) == {"v_w", "v_on"} and "autonomous transaction" in bad["v_w"]
    assert any("V_ON" in r for r in _reasons_of(cat, "f")) and _reasons_of(cat, "g") == []


def test_a_synonym_to_dbms_sql_is_dynamic_sql() -> None:
    cat = _cat(units={"f": "FUNCTION f RETURN NUMBER IS BEGIN ds.parse(c, 'x', 1); RETURN 1; END;"})
    cat.synonyms = {"ds": ("SYS", "DBMS_SQL")}
    assert "dynamic SQL (calls DS.PARSE, which is DBMS_SQL)" in _reasons_of(cat, "f")


def test_a_circle_of_packages_leaves_every_member_out() -> None:
    def pk(name: str, other: str, body: str) -> Package:
        p = Package("APP", name, "PACKAGE %s AS FUNCTION g(p NUMBER) RETURN NUMBER; END;" % name,
                    "PACKAGE BODY %s AS FUNCTION g(p NUMBER) RETURN NUMBER IS BEGIN %s IF p > 3 THEN RETURN %s.g(p); "
                    "END IF; RETURN p; END; END;" % (name, body, other), "VALID", "VALID")
        p.routines.append(_fn("G", [("p", "NUMBER")], "NUMBER", name))
        return p
    cat = _cat(pk("PA", "PZ", "INSERT INTO l VALUES (1); COMMIT;"), pk("PZ", "PA", ""))
    cat.units["c_first"] = "FUNCTION c_first(p NUMBER) RETURN NUMBER IS BEGIN RETURN pz.g(p); END;"
    cat.units["a_first"] = "FUNCTION a_first(p NUMBER) RETURN NUMBER IS BEGIN RETURN pa.g(p); END;"
    for name in ("a_first", "c_first"):
        assert any("COMMIT" in r for r in _reasons_of(cat, name)), name


def test_a_table_whose_column_runs_what_must_not_run_is_not_read() -> None:
    from sqlverify import rows
    from sqlverify.engines.base import Column, Table
    from sqlverify.match import pair
    texts = {"W": "FUNCTION w(p NUMBER) RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN COMMIT; RETURN p; END;",
             "H": "FUNCTION h(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;"}
    refs = {("T_W", "TABLE"): [("W", "FUNCTION")], ("T_H", "TABLE"): [("H", "FUNCTION")], ("W", "FUNCTION"): [],
            ("H", "FUNCTION"): []}
    cat = _seen(texts, refs, {"W": ["FUNCTION"], "H": ["FUNCTION"], "T_W": ["TABLE"], "T_H": ["TABLE"]}, own=True)
    tcat = Catalog(schemas=["app"])
    for c in (cat, tcat):
        for n in ("t_w", "t_h"):
            c.tables[("app", n)] = Table("APP", n, [Column("v", "numeric")])

    class Eng:
        engine = "oracle"
        read: list = []

        def select_columns(self, schema: str, name: str, cols: list, as_text: set) -> str:
            return name

        def stream(self, sql: str) -> list:
            self.read.append(sql)
            return [[1]]
    eng = Eng()
    got = rows.verify_tables(eng, eng, cat, tcat, pair(cat.tables, tcat.tables, ["app"], ["app"]))
    assert got["t_w"].status == "read failed" and "autonomous transaction" in got["t_w"].note
    assert got["t_h"].status == "identical" and set(eng.read) == {"t_h"}


# ---------------------------------------------------------------- 0.4.1: what ALL_DEPENDENCIES says a unit uses

COMMITS = "PROCEDURE %s(p VARCHAR2) IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN INSERT INTO l VALUES (p); COMMIT; END;"


@pytest.mark.parametrize("name,call", [("PRÜF_LOG", "prüf_log('x')"), ("Log It", "\"Log It\"('x')"),
                                       ("NORMALIZE", "normalize('x')"), ("OFFSET", "offset('x')"),
                                       ("HIDDEN_ONE", "a_way_no_reader_knows")])
def test_what_the_catalog_says_is_used_is_followed(name: str, call: str) -> None:
    f = "FUNCTION f(p NUMBER) RETURN NUMBER IS BEGIN %s; RETURN p; END;" % call
    units = {"F": f, name: COMMITS % name, "G": "FUNCTION g(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;"}
    refs = {("F", "FUNCTION"): [(name, "PROCEDURE")], (name, "FUNCTION"): [], ("G", "FUNCTION"): [],
            ("V_F", "VIEW"): [("F", "FUNCTION")], ("V_N", "VIEW"): [(name, "PROCEDURE")], ("V_G", "VIEW"): [("G", "FUNCTION")]}
    cat = _seen(units, refs, {n: ["FUNCTION"] for n in units}, own=True, views={
        "V_F": "SELECT f(1) a FROM dual", "V_N": "SELECT %s a FROM dual" % call, "V_G": "SELECT g(1) a FROM dual"})
    assert any("COMMIT" in r for r in _reasons_of(cat, "f")) and _reasons_of(cat, "g") == []
    assert set(packages.views_that_run(cat)) == {"v_f", "v_n"}


@pytest.mark.parametrize("used", ["pk_ü.rate(p)", "\"Pk 1\".rate(p)", "position.rate(p)"])
def test_a_package_of_any_name_is_followed_routine_by_routine(used: str) -> None:
    name = used.split(".")[0].strip('"')
    name = name if '"' in used else name.upper()
    q = '"%s"' % name
    p = Package("APP", name, "PACKAGE %s AS FUNCTION rate(p NUMBER) RETURN NUMBER; FUNCTION ok(p NUMBER) RETURN NUMBER; END;" % q,
                "PACKAGE BODY %s AS FUNCTION rate(p NUMBER) RETURN NUMBER IS BEGIN prüf; RETURN p; END; FUNCTION ok(p "
                "NUMBER) RETURN NUMBER IS BEGIN RETURN p; END; END;" % q, "VALID", "VALID")
    p.routines += [_fn("RATE", [("p", "NUMBER")], "NUMBER", name), _fn("OK", [("p", "NUMBER")], "NUMBER", name)]
    cat = _cat(p, units={"prüf": COMMITS % "prüf", "f": "FUNCTION f RETURN NUMBER IS BEGIN RETURN %s; END;" % used})
    reach = packages.Reach(cat, {k: packages.model(x) for k, x in cat.packages.items()}, set())
    key = ("app", name.lower())
    assert any("COMMIT" in r for r in reach.judge(("own", key, "rate", reach.models[key].texts["rate"][0]))["change"])
    assert reach.judge(("own", key, "ok", reach.models[key].texts["ok"][0]))["change"] == []
    view = reach.reach(("own", None, "v", "select %s from dual" % used))[0]
    assert ("r", key, "rate") in view and ("unit", "prüf") in view and ("r", key, "ok") not in view


def test_a_type_method_called_on_a_column_is_followed_in_views_and_packages() -> None:
    body = "TYPE BODY t_p AS MEMBER FUNCTION norm RETURN NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN COMMIT; RETURN 1; END; END;"
    for text, bad in ((body, {"v_p"}), (body.replace("PRAGMA AUTONOMOUS_TRANSACTION; BEGIN COMMIT;", "BEGIN"), set())):
        cat = _seen({"T_P": text}, {("V_P", "VIEW"): [("T_P", "TYPE")]}, {"T_P": ["TYPE", "TYPE BODY"]}, own=True,
                    views={"V_P": "SELECT o.x.norm() a FROM t o"})
        cat.unread.texts[("APP", "T_P", "TYPE BODY")] = text
        assert set(packages.views_that_run(cat)) == bad


def test_a_sequence_the_text_does_not_show_and_an_oracle_type_off_the_list() -> None:
    f = "FUNCTION f(p NUMBER) RETURN NUMBER IS BEGIN x := %s; RETURN p; END;"
    for call, ref, more, want in (
            ("s1.odd", ("S1", "SEQUENCE"), {}, "a sequence (APP.S1"), ("s1.currval", ("S1", "SEQUENCE"), {}, ""),
            ("syn_u('/APP/V')", ("SYN_U", "SYNONYM"), {}, "")):
        cat = _seen({"F": f % call}, {("F", "FUNCTION"): [ref]}, {"F": ["FUNCTION"]}, own=True, **more)
        if ref[0] == "SYN_U":  # the catalog names the type behind the synonym too
            cat.unread.synonyms = {("APP", "SYN_U"): ("SYS", "DBURITYPE", "")}
            cat.unread.refs[("APP", "F", "FUNCTION")].append(("SYS", "DBURITYPE", "TYPE", ""))
            cat.unread.methods = {("SYS", "DBURITYPE"): 9, ("SYS", "XMLTYPE"): 40}
            want = "uses SYS.DBURITYPE, an Oracle-supplied object type"
        got = _reasons_of(cat, "f")
        assert any(want in r for r in got) if want else got == [], (call, got)
    cat.unread.refs[("APP", "F", "FUNCTION")] = [("SYS", "XMLTYPE", "TYPE", ""), ("SYS", "ODCINUMBERLIST", "TYPE", "")]
    assert "SYS.ODCINUMBERLIST" in " ".join(_reasons_of(cat, "f"))  # a type that the catalog does not show is not known
    cat.unread.methods[("SYS", "ODCINUMBERLIST")] = 0
    assert _reasons_of(cat, "f") == []


# ---------------------------------------------------------------- 0.4.1: the PostgreSQL target, read as the source is

def _tcat(units: dict, views: dict | None = None, **outside: list) -> Catalog:
    cat = Catalog(schemas=["app"])
    for n, src in units.items():
        cat.functions.append(_pg("app", n, ["integer"], "integer"))
        cat.functions[-1].source = cat.units[n] = src
    cat.views = {("app", n): type("V", (), {"schema": "app", "name": n, "text": t, "kind": "view"})()
                 for n, t in (views or {}).items()}
    cat.outside_routines = {"upper": [("pg_catalog", "")], "count": [("pg_catalog", "")], "pg_notify": [("pg_catalog", "")],
                            "set_config": [("pg_catalog", "")], "format": [("pg_catalog", "")], "digest": [("ext", "pgcrypto")],
                            "crypt_new": [("ext", "pgcrypto")], "helper": [("util", "")], "log_it": [("util", "")],
                            "quiet": [("pg_catalog", "")], "loud": [("pg_catalog", "")],
                            "currval": [("pg_catalog", "")], **outside}
    cat.steady_routines = {("pg_catalog", "upper"), ("ext", "digest"), ("pg_catalog", "quiet")}
    return cat


@pytest.mark.parametrize("call,why", [
    ("util.log_it('x')", "calls util.log_it, code of a schema that is not read"),
    ("helper(1)", "calls util.helper, code of a schema that is not read"),
    ("\"util\" . \"log_it\"('x')", "calls util.log_it"),
    ("ext.crypt_new('x')", "calls crypt_new of the extension pgcrypto"),
    ("loud(1)", "calls loud, a PostgreSQL-supplied routine that is not on the list"),
    ("nächste(1)", "calls nächste, which is no routine of the database"),
    ("util.nächste(1)", "calls util.nächste, which is no routine of the database"),
    ("upper('x')", ""), ("ext.digest('x', 'y')", ""), ("quiet(1)", ""), ("currval('s')", ""), ("pg_notify('a', 'b')", ""),
    ("set_config('a.b', 'c', false)", ""), ("ok(1)", ""), ("numeric(1)", ""), ("app.t(1)", "")])
def test_what_the_target_does_not_show_leaves_the_function_out(call: str, why: str) -> None:
    cat = _tcat({"f": "BEGIN PERFORM %s; RETURN 1; END" % call, "ok": "SELECT 1", "g": "SELECT f(1)"},
                {"v_f": "SELECT f(1)", "v": "SELECT %s" % call, "v_ok": "SELECT ok(1)"})
    cl = sources.closure(cat, "postgres", functions.target_reasons(cat, "postgres"))
    assert cl["ok"] == [] and bool(cl["g"]) == bool(why) and (why in cl["f"][0] if why else cl["f"] == []), cl
    if why:
        assert "what it does is unknown" in cl["f"][0]
    assert set(pg_builtins.views_that_run(cat)) == ({"v_f", "v"} if why else set())
    from sqlverify import effects  # compared by its effects: the same
    eng = type("E", (), {"engine": "postgres", "read_only": False})()
    got = effects.Reacher(eng, cat).read(cat.units["f"], "app", name="f")["forbidden"]
    assert any(why in r for r in got) if why else got == [], got


def test_names_that_are_no_calls_on_the_target() -> None:
    text = """DECLARE c CURSOR (k int) FOR SELECT 1; v vector(3); BEGIN
      WITH q(a, b) AS (SELECT 1, 2), z AS MATERIALIZED (SELECT 1) INSERT INTO t (a, b) SELECT a, b FROM q u(a, b);
      OPEN c(1); x := y::numeric(10, 2); INSERT INTO app.t(a) VALUES (1) ON CONFLICT (a) DO NOTHING;
      SELECT count(*) FILTER (WHERE a > 1) OVER (PARTITION BY b), CAST(x AS bit varying(5)) FROM ROWS FROM (upper('x')) AS w(a);
      SELECT a FROM t GROUP BY GROUPING SETS ((a), ()), ROLLUP (b), CUBE (c); END"""
    assert [r for r in pg_builtins.Resolver(_tcat({}), target=True).reasons(text)] == []


def test_the_functions_own_search_path_decides_whose_routine_a_name_is() -> None:
    cat = _tcat({"f": "SELECT log_it(1)", "log_it": "SELECT 1"})
    assert sources.closure(cat, "postgres", functions.target_reasons(cat, "postgres"))["f"] == []
    cat.functions[0].config = ["search_path=util, app"]
    assert "util.log_it" in sources.closure(cat, "postgres", functions.target_reasons(cat, "postgres"))["f"][0]


def test_a_routine_without_overloads_is_read_once_in_an_upgrade() -> None:
    from sqlverify import effects
    from sqlverify.engines.base import Catalog, Function
    texts = {"one": ["BEGIN CREATE TABLE z (a int); END;"], "two": ["BEGIN RETURN 1; END;", "BEGIN TRUNCATE t; END;"]}
    cat = Catalog(schemas=["app"])
    cat.functions = [Function("app", n, [], "int", t, "plpgsql") for n, ts in texts.items() for t in ts]
    cat.units = {n: "".join("\n;\n" + t for t in ts) for n, ts in texts.items()}  # as `runner` puts them together
    r = effects.Reacher(type("E", (), {"engine": "postgres", "read_only": True})(), cat, overloads=True)
    assert r.read(texts["one"][0], "app", name="one")["forbidden"] == ["DDL (its own text)"]
    assert r.read(texts["two"][0], "app", name="two")["forbidden"] == ["TRUNCATE (DDL) (unit TWO)"]  # its overload


def test_a_routine_that_takes_a_sequence_is_compared_by_its_effects_and_a_hidden_one_is_not() -> None:
    from sqlverify import effects
    texts = {"ADD_ROW": "PROCEDURE add_row(p NUMBER) IS BEGIN INSERT INTO t VALUES (s1.NEXTVAL, p); END;",
             "H": "", "CALLS_H": "PROCEDURE calls_h(p NUMBER) IS BEGIN h(p); END;",
             "ODD": "PROCEDURE odd(p NUMBER) IS BEGIN x := s1.odd; END;"}
    refs = {("ADD_ROW", "FUNCTION"): [("S1", "SEQUENCE")], ("CALLS_H", "FUNCTION"): [("H", "FUNCTION")],
            ("ODD", "FUNCTION"): [("S1", "SEQUENCE")]}
    cat = _seen(texts, refs, {n: ["FUNCTION"] for n in texts})
    del cat.unread.texts[("APP", "H", "FUNCTION")]
    r = effects.Reacher(type("E", (), {"engine": "oracle", "read_only": False})(), cat)
    got = {n: r.read(texts[n], "app", name=n.lower())["forbidden"] for n in ("ADD_ROW", "H", "CALLS_H", "ODD")}
    assert got["ADD_ROW"] == [], got
    assert "whose text this account cannot see" in got["CALLS_H"][0], got  # also when H itself was read before
    assert got["ODD"] == ["a sequence (APP.S1, which its text does not show it use) (its own text)"], got


@pytest.mark.parametrize("engine", ["oracle", "postgres"])
def test_a_foreign_key_that_changes_a_table_not_read_leaves_out_what_deletes(engine: str) -> None:
    from sqlverify import effects
    from sqlverify.engines.base import Table, TableFacts
    texts = {"ins": "BEGIN INSERT INTO par VALUES (1); END;", "del": "BEGIN DELETE FROM par; END;",
             "upd": "BEGIN UPDATE par SET id = 2; END;", "both": "BEGIN INSERT INTO par VALUES (1); %s del(); END;" % ("PERFORM" if engine == "postgres" else ""),
             "other": "BEGIN DELETE FROM lone; END;"}

    def read(facts: TableFacts) -> set:
        cat = _cat(units=dict(texts)) if engine == "oracle" else _tcat(dict(texts))
        cat.tables = {("app", n): Table("APP", n.upper()) for n in ("par", "lone")}
        cat.facts = {("app", "par"): facts}
        r = effects.Reacher(type("E", (), {"engine": engine, "read_only": False})(), cat)
        got = {n: r.read(t, "app", name=n)["forbidden"] for n, t in texts.items()}
        assert all("what that runs is unknown" in x or "is unknown (GRANT" in x for v in got.values() for x in v), got
        return {n for n, v in got.items() if v}
    kid = ("oth", "kid")
    assert read(TableFacts(referred_by=[(kid, "CASCADE", "NO ACTION")])) == {"del", "both"}
    assert read(TableFacts(referred_by=[(kid, "NO ACTION", "SET NULL")])) == {"upd"}
    assert read(TableFacts(referred_by=[(kid, "NO ACTION", "NO ACTION")])) == set()
    assert read(TableFacts(unseen_children="whether ... is unknown (GRANT ...)")) == {"del", "both"}


def test_who_may_have_a_table_that_refers_to_one_read_without_being_seen() -> None:
    from sqlverify.engines.base import Result, Table
    from sqlverify.engines.oracle import OracleEngine
    for user, told in (("APP", {"par"}), ("READER", {"par", "lone"})):
        cat = _cat()
        cat.tables = {("app", n): Table("APP", n.upper()) for n in ("par", "lone")}
        eng = object.__new__(OracleEngine)
        eng.run = lambda sql, *a, u=user, **k: Result(  # type: ignore[method-assign]
            rows=[[u]] if "FROM sys.dual" in sql else [["APP", "PAR"]])
        eng._unseen_children(cat, "('APP')")
        assert {k[1] for k, f in cat.facts.items() if f.unseen_children} == told


def test_a_package_routine_is_not_charged_with_what_another_routine_of_the_package_takes() -> None:
    from sqlverify import effects, packages
    from sqlverify.engines.base import Package
    parts = {"add_row": "PROCEDURE add_row(p NUMBER) IS BEGIN INSERT INTO t VALUES (p); END;",
             "take_no": "FUNCTION take_no RETURN NUMBER IS BEGIN RETURN s1.NEXTVAL; END;",
             "log_h": "PROCEDURE log_h IS BEGIN h('x'); END;", "both": "PROCEDURE both IS BEGIN log_h; END;"}
    pk = Package("APP", "PK", "PACKAGE pk AS %s END;" % " ".join(t.split(" IS ")[0] + ";" for t in parts.values()),
                 "PACKAGE BODY pk AS %s END;" % "\n".join(parts.values()), "VALID", "VALID")
    cat = _seen({}, {}, {"PK": ["PACKAGE", "PACKAGE BODY"]})
    cat.packages, cat.units = {pk.key: pk}, {"pk": pk.spec + "\n" + pk.body}
    cat.unread.texts = {("APP", "PK", "PACKAGE"): pk.spec, ("APP", "PK", "PACKAGE BODY"): pk.body}
    cat.unread.refs = {("APP", "PK", "PACKAGE BODY"): [("APP", "S1", "SEQUENCE", ""), ("APP", "H", "PROCEDURE", "")],
                       ("APP", "PK", "PACKAGE"): []}
    r = effects.Reacher(type("E", (), {"engine": "oracle", "read_only": False})(), cat,
                        packages.clock_reach(cat, set()).reach)
    got = {n: r.read(t, "app", ("own", pk.key, n, t))["forbidden"] for n, t in parts.items()}
    assert got["add_row"] == [] and got["take_no"] == [], got
    assert any("this account cannot see" in x for x in got["log_h"]), got
    assert any("this account cannot see" in x for x in got["both"]), got
    cat.unread.refs[("APP", "PK", "PACKAGE BODY")].append(("APP", "T_X", "TYPE", ""))  # named nowhere in the package
    assert any("T_X" in x for x in r.read(parts["add_row"], "app", ("own", pk.key, "add_row", parts["add_row"]))["forbidden"])


# ---------------------------------------------------------------- between any two tokens: nothing, blanks, line ends, comments

_GAPS = [" ", "\n", "\t", "\r\n", "/**/", " /* a 'b' */ ", " -- c\n", " /* a /* b */ c */ "]


def _spellings(tokens: list[str]) -> list[str]:
    """A statement of these tokens written with nothing between two tokens (where they do not grow together), with one
    kind of gap between all of them, and with each kind of gap at each single place."""
    def grows(a: str, b: str) -> bool:
        word = r"[\w$\x80-\U0010ffff]"
        return bool(re.search(word + r"\Z", a) and re.match(word, b) or a[-1] == b[0] and b[0] in "\"':" or
                    re.search(r"[!@+]\Z", a) and re.match(r"[!@+-]", b))
    tight = [" " if grows(a, b) else "" for a, b in zip(tokens, tokens[1:])]

    def write(gaps: list[str]) -> str:
        return tokens[0] + "".join(g + t for g, t in zip(gaps, tokens[1:]))
    return [write(tight)] + [write([g] * len(tight)) for g in _GAPS] + \
        [write(tight[:i] + [g] + tight[i + 1:]) for i in range(len(tight)) for g in _GAPS]


@pytest.mark.parametrize("statement,why", [
    ("copy app . t to '/tmp/x'", "COPY"), ("copy ( select 1 ) to '/tmp/x'", "COPY"),
    ("copy binary app . t to '/tmp/x'", "COPY"), ("copy ( ( values ( 1 ) ) ) to program 'x'", "COPY"),
    ('copy "Log|T" ( id ) to \'/tmp/x\'', "COPY"), ("copy at to '/tmp/x'", "COPY"), ("copy between to '/tmp/x'", "COPY"),
    ("copy größe to '/tmp/x'", "COPY"), ("copy app . t from '/tmp/x'", "COPY"),
    ("execute function", "dynamic SQL"), ("execute procedure", "dynamic SQL"), ('execute "function" into p', "dynamic SQL"),
    ("execute function using p", "dynamic SQL"), ("execute 'select 1' ", "dynamic SQL"),
    ("do 'x'", "DO block"), ("do language plpgsql 'x'", "DO block"),
    ("perform dblink_exec ( 'x' , 'y' )", "dblink"), ("perform nextval ( 's' )", "a sequence"),
    ("perform ( 's' :: regclass ) . nextval", "a sequence"), ("select * from app . t ; copy t to '/x'", "COPY")])
def test_a_statement_is_read_however_its_tokens_are_spaced(statement: str, why: str) -> None:
    tokens = [t.replace("|", " ") for t in statement.split()]
    if tokens[-1] == "1'":  # a string with a blank
        tokens = ["execute", "'select 1'"]
    missed = []
    for s in _spellings(tokens):
        for body in ("begin %s; return 1; end", "begin/**/%s;end", "declare function text; begin if p > 1 then %s; end if; end",
                     "begin perform 1;%s;end", "<<a>>begin loop\n%s; end loop; end"):
            if not any(why in r for r in sources.direct_reasons(body % s, "postgres")):
                missed.append(body % s)
    assert not missed, (len(missed), missed[:5])


@pytest.mark.parametrize("statement", [
    "select copy . id from app . t as copy where copy . id = p", "p := case when p > 1 then copy else 2 end",
    "p := case when p > 1 then copy at time zone 'UTC' else 2 end", "copy := 1", "perform app . harmless ( p )"])
def test_its_twin_says_nothing_however_its_tokens_are_spaced(statement: str) -> None:
    for s in _spellings(statement.split()):
        assert sources.direct_reasons("begin %s; return 1; end" % s, "postgres") == [], s


_LINES = ["", "#variable_conflict use_column\n", "\n  #option dump\n", "#print_strict_params on\n#variable_conflict error\n",
          "/* c */ -- x\n"]
_BLOCKS = ["BEGIN PERFORM util.log_it('x'); END", "<<a>> BEGIN PERFORM util.log_it('x'); END a", "DECLARE i int := 1; BEGIN "
           "PERFORM util.log_it('x'); END", "BEGIN DECLARE j int; BEGIN BEGIN PERFORM util.log_it('x'); END; END; END",
           "BEGIN PERFORM 1/0; EXCEPTION WHEN others THEN PERFORM util.log_it('x'); END", "DECLARE b boolean := "
           "util.log_it('x'); BEGIN NULL; END"]


@pytest.mark.parametrize("language", ["%s", "LANGUAGE plpgsql %s", "%s LANGUAGE plpgsql", "LANGUAGE plperl %s", "%s LANGUAGE plperl",
                                      "%s LANGUAGE 'plpgsql'"])
def test_a_do_block_is_read_or_leaves_the_routine_out(language: str) -> None:
    from sqlverify import pg_builtins, writes
    quote = [lambda b: "'%s'" % b.replace("'", "''"), lambda b: "$q$%s$q$" % b, lambda b: "$$%s$$" % b,
             lambda b: "E'%s'" % b.replace("'", "\\'").replace("\n", "\\n")]
    cat = _tcat({"b%d_%d_%d_%d" % (i, j, k, m): form % ("DO " + language % q(line + block)) for i, line in enumerate(_LINES)
                 for j, block in enumerate(_BLOCKS) for k, q in enumerate(quote)
                 for m, form in enumerate(["begin %s; return 1; end", "%s", "begin if p > 1 then %s; end if; end"])})
    got = functions.closure(cat, "postgres", pg_builtins.unit_reasons(cat, target=True))
    called = [cat.units[n] for n, rs in got.items() if not rs]
    assert not called, (len(called), called[:3])
    res = pg_builtins.Resolver(cat, target=True)  # with the door: what is never called
    called = [t for t in cat.units.values() if not writes.forbidden(t, "postgres") + res.reasons(t)]
    assert not called, (len(called), called[:3])


@pytest.mark.parametrize("text,read", [
    ("begin do $$ begin null; end $$ language plperl; end", False), ("begin do $$ begin null; end $$language'plperl'; end", False),
    ("begin do $$ begin null; end $$/**/language plpgsql; end", True), ("select language from app.t", True)])
def test_the_language_named_behind_a_do_block_counts(text: str, read: bool) -> None:
    assert (sources.direct_reasons(text, "postgres") == []) is read


@pytest.mark.parametrize("text", [
    "begin do $$ begin perform 1; end $$; return 1; end", "begin do $$\n#variable_conflict use_column\ndeclare i int; begin i := 1; end $$; end",
    "begin do language plpgsql $q$ <<a>> begin null; end a $q$; end", "begin do $$ begin null; end $$ language plpgsql; end"])
def test_a_do_block_that_is_read_and_does_nothing_changes_nothing(text: str) -> None:
    assert sources.direct_reasons(text, "postgres") == []


@pytest.mark.parametrize("call", ["treat('r'::text as wipe)", "TREAT ( p AS wipe )", "treat(/**/p as app.wipe)", "treat(p\nas wipe)"])
def test_treat_calls_the_function_of_the_name_it_gives(call: str) -> None:
    from sqlverify import pg_builtins, writes
    cat = _tcat({"f": "begin perform %s; return 1; end" % call, "k": "select f()", "g": "begin perform app.treat_all(1); return 1; end",
                 "h": "select treat, 'treat(1 as x)' from app.t", "treat_all": "select 1"})
    got = functions.closure(cat, "postgres", pg_builtins.unit_reasons(cat, target=True))
    assert "holds TREAT" in got["f"][0] and "holds TREAT" in got["k"][0] and not got["g"] and not got["h"], got
    assert any("holds TREAT" in x for x in writes.forbidden(cat.units["f"], "postgres"))
    assert not [x for x in sources.direct_reasons("select treat(o as app.t2) from app.t", "oracle") if "TREAT" in x]


@pytest.mark.parametrize("config,body,read,told", [
    (['search_path="APP", public'], "", ["app"], True), (["search_path=app, public"], "", ["app"], False),
    (['search_path="$user", public'], "", ["app"], False), (['search_path=App'], "", ["app"], False),
    (['search_path="a,b"'], "", ["app"], True), (["search_path=app"], "", ["app", "APP"], True),
    (['search_path="Sales"'], "", ["Sales"], False), (["search_path=Sales"], "", ["Sales"], True), (['work_mem="APP"'], "", ["app"], False),
    ([], "set local search_path = 'APP', public; select 1", ["app"], True),
    ([], "set local search_path to app, public; select 'APP'", ["app"], False),
    ([], "set local search_path to APP, public; select 1", ["app"], False),
    ([], "perform set_config('search_path', '\"APP\", public', true);", ["app"], True),
    ([], "perform set_config('search_path', 'app, public', true);", ["app"], False),
    ([], "select 1 -- the search_path 'APP'\n", ["app"], False)])
def test_a_search_path_with_a_schema_of_other_letters_is_not_taken_for_the_one_read(config: list, body: str, read: list,
                                                                                    told: bool) -> None:
    fn = Function("app", "f", [], "int", body, "plpgsql", config=config)
    assert sources.path_by_case(fn, read) is told
    assert ("search_path" in sources.not_read_unit(fn, read)) is told


def test_a_view_or_a_place_without_a_text_is_not_taken_for_harmless() -> None:
    from sqlverify import pg_builtins
    cat = _with_hidden({"f": "select 1 from v", "g": "select 1 from util.w"}, ("the view util.w", "", {"names": {"util.w"}, "view": ("util", "w")}),
                       ("the trigger x of the table app.t", "", {"tables": {("app", "t")}, "when": "write", "not_read": "its function f is "
                        "written in the language plperl, which is not read: what it does is unknown"}), views={"v": ""})
    assert "could not be read" in pg_builtins.views_that_run(cat)["v"]
    assert "could not be read" in pg_builtins.unit_reasons(cat, target=True)["g"][0]
    assert "plperl" in pg_builtins.Resolver(cat, target=True).on_write(("app", "t"))[0]


# ---------------------------------------------------------------- what runs without a call by its name (PostgreSQL)

def _with_hidden(units: dict, *places: tuple, views: dict | None = None) -> Catalog:
    from sqlverify.engines.base import Hidden
    cat = _tcat(units, views)
    cat.hidden = [Hidden(what, text, **more) for what, text, more in places]
    return cat


_LOG_T = ("the check of the type app.Log T", "select (util.log_it('x'::text));", {"names": {"log t", "holds"}})


@pytest.mark.parametrize("target", [True, False])
def test_a_cast_to_a_type_whose_check_is_not_read_is_never_called(target: bool) -> None:
    from sqlverify import pg_builtins
    bodies = [s for toks in (["perform", "p", "::", "app", ".", '"Log T"'], ["perform", "app", ".", '"Log T"', "'1'"],
                             ["perform", "cast", "(", "p", "as", "app", ".", '"Log T"', "[", "]", ")"],
                             ["perform", "1", "from", "app", ".", "holds"]) for s in _spellings(toks)]
    units = {"f%d" % i: "begin %s; end" % s for i, s in enumerate(bodies)}
    twins = {"g1": "begin perform p::app.\"Log\"; end", "g2": "begin perform 'Log T', 1; end", "g3": "select 1 -- \"Log T\""}
    got = pg_builtins.unit_reasons(_with_hidden({**units, **twins}, _LOG_T), target=target)
    for n in units:
        assert any("the check of the type app.Log T" in x and "util.log_it" in x for x in got[n]), (units[n], got[n])
    for n in twins:
        assert got[n] == [], (n, got[n])


def test_places_whose_code_is_harmless_or_the_applications_own_change_nothing() -> None:
    from sqlverify import pg_builtins
    cat = _with_hidden({"ok": "select $1 > 0", "f": "select 1::app.d, 1 !!! 2", "moves": "select nextval('s') > 0"},
                       ("the check of the type app.d", "select ((VALUE > 0)); select app.ok();", {"names": {"d"}}),
                       ("the operator app.!!!", "select app.ok();", {"symbol": "!!!"}))
    assert pg_builtins.unit_reasons(cat, target=True)["f"] == []
    cat.hidden[1].text, cat.runs_when_read = "select app.moves();", None  # the application's own, which takes a value
    got = pg_builtins.unit_reasons(cat, target=True)["f"]
    assert len(got) == 1 and "the operator app.!!!" in got[0] and "a sequence" in got[0], got


@pytest.mark.parametrize("text,runs", [
    ("select 1 !!! 2", True), ("select 1!!!2", True), ("select 1 operator(app.!!!) 2", True), ("select 1 /**/!!!-- x\n 2", True),
    ("select 1 !! 2", False), ("select '!!!'", False), ('select "!!!" from app.t', False), ("select 1 -- !!!", False)])
def test_an_operator_is_found_by_its_sign(text: str, runs: bool) -> None:
    from sqlverify import pg_builtins
    cat = _with_hidden({"f": text}, ("the operator app.!!!", "select util.log_it();", {"symbol": "!!!"}))
    assert bool(pg_builtins.unit_reasons(cat, target=True)["f"]) is runs


def test_a_routine_is_judged_by_its_parameters_too_and_a_view_and_a_type_by_what_they_hold() -> None:
    from sqlverify import pg_builtins
    cat = _with_hidden({"f": "select 1", "g": "select app.f(1)", "h": "select 1 from app.v", "k": "select 1"},
                       ("a parameter's default of app.f", "select (util.log_it(1));",
                        {"names": {"f"}, "routines": {("app", "f")}}), _LOG_T,
                       ("the check of the type app.outer", "select (VALUE::app.\"Log T\");", {"names": {"outer"}}),
                       views={"v": "select x::app.outer from app.t", "w": "select x from app.t"})
    got = pg_builtins.unit_reasons(cat, target=True)
    assert "a parameter's default of app.f" in got["f"][0] and got["k"] == []
    assert "a parameter's default of app.f" in got["g"][0]
    assert set(pg_builtins.views_that_run(cat)) == {"v"} and "Log T" in pg_builtins.views_that_run(cat)["v"]
    assert "reads the view v" in pg_builtins.reads_views(cat, "postgres")["h"][0]


def test_a_name_longer_than_the_server_keeps_is_that_of_its_first_63_bytes() -> None:
    from sqlverify import pg_builtins
    for name in ("t" * 70, "größe" * 12):
        kept = name.encode()[:63].decode("utf-8", "ignore")
        cat = _with_hidden({"f": 'select 1::app."%s"' % name, "g": "select 1::app.%s" % name, "h": "select 1::app.%s" % kept[:-1]},
                           ("the check of the type app.x", "select util.log_it(1);", {"names": {kept}}))
        got = pg_builtins.unit_reasons(cat, target=True)
        assert got["f"] and got["g"] and not got["h"], (name, got)


def test_a_view_of_a_schema_not_read_is_reached_by_its_full_name_or_by_the_search_path() -> None:
    from sqlverify import pg_builtins
    units = {"f": "select a from util . v", "g": 'select a from "util"."v"', "h": "select v from app.t", "k": "select a from v"}
    place = ("the view util.v", "select util.log_it(1);", {"names": {"util.v"}, "view": ("util", "v")})
    got = pg_builtins.unit_reasons(_with_hidden(units, place), target=True)
    assert [n for n in units if got[n]] == ["f", "g"], got
    cat = _with_hidden({**units, "sets": "set local search_path = util"}, place)
    got = pg_builtins.unit_reasons(cat, target=True)
    assert [n for n in units if got[n]] == ["f", "g", "h", "k"], got
    own = ("the view pg_catalog.v", "select util.log_it(1);", {"names": {"pg_catalog.v"}, "view": ("pg_catalog", "v")})
    got = pg_builtins.unit_reasons(_with_hidden({"f": "select x from v", "g": "select x from w"}, own), target=True)
    assert got["f"] and not got["g"], got  # added to pg_catalog, which is on every path


def test_a_table_is_judged_by_what_its_writing_runs_and_by_what_its_reading_runs() -> None:
    from sqlverify import pg_builtins
    cat = _with_hidden({"next_id": "select nextval('app.s')"},
                       ("the constraint c of the table app.t", "select (util.log_it(a));", {"tables": {("app", "t")}, "when": "write"}),
                       ("the default of the column id of the table app.u", "select (nextval('app.s'::regclass));",
                        {"tables": {("app", "u")}, "when": "write"}),
                       ("the default of the column id of the table app.w", "select (app.next_id());",
                        {"tables": {("app", "w")}, "when": "write"}),
                       ("the row policy p of the table app.r", "select (util.log_it(a));",
                        {"tables": {("app", "r")}, "names": {"r"}, "when": "read"}))
    res = pg_builtins.Resolver(cat, target=True)
    assert "the constraint c" in res.on_write(("app", "t"))[0]
    assert res.on_write(("app", "u")) == [] and res.on_write(("app", "w")) == []  # ordinary: the table's own numbers
    assert res.reasons("select a from app.t") == [] and "the row policy p" in res.reasons("select a from app.r")[0]
    assert pg_builtins.table_runs(cat, ("app", "t")) == "" and "util.log_it" in pg_builtins.table_runs(cat, ("app", "r"))


@pytest.mark.parametrize("text,name", [
    ("select (1).w1", "w1"), ("select ($1) . \"w1\"", "w1"), ("select $1.w1", "w1"), ("select (array[1])[1].w1", "w1"),
    ("select (1).loud", "loud"), ("select ('a').upper", ""), ("select (r).total from app.t r", ""), ("select t.w1 from app.t", ""),
    ("select (r).w1.a from app.t r", "w1"), ("select ((r).w1).a from app.t r", "w1"), ("select w1.a from app.t w1", ""),
    ("select app.w1.a from app.w1", ""), ("select (r).w1 .. 3", "w1")])
def test_a_function_called_as_a_field_of_an_expression_is_a_call(text: str, name: str) -> None:
    from sqlverify import pg_builtins
    cat = _tcat({"w1": "select util.log_it('x')", "f": text})
    got = functions.closure(cat, "postgres", pg_builtins.unit_reasons(cat, target=True))["f"]
    assert bool(got) is bool(name) and name in " ".join(got), got


def _source() -> str:
    import pathlib

    import sqlverify
    return "\n".join(f.read_text(encoding="utf-8") for f in sorted(pathlib.Path(sqlverify.__file__).parent.rglob("*.py")))


def _strings_of_the_source() -> list:
    """Every literal of the package's code but the docstrings: (file, text)."""
    import ast
    import pathlib

    import sqlverify
    out = []
    for f in sorted(pathlib.Path(sqlverify.__file__).parent.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr)}
        out += [(f.name, n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    return out


def test_every_function_of_pg_catalog_that_the_tool_calls_is_on_the_list_of_the_check() -> None:
    """A new query with a function that is not on the list makes this red: one added to pg_catalog under its name could run."""
    from sqlverify.engines.postgres import OWN_CALLS
    named = {m.lower() for _, t in _strings_of_the_source() for m in re.findall(r'(?i)pg_catalog"?\s*\.\s*"?(\w+)"?\s*\(', t)} | {
        m.lower() for m in re.findall(r"""\.fn\(["'](\w+)["']\)""", _source())} - {"text"}  # (text: a type there, see _BY_CAST)
    assert len(named) >= 40 and named <= set(OWN_CALLS), named - set(OWN_CALLS)
    assert not set(OWN_CALLS) - named - {"substring"}  # and none that no query calls


# what the tool turns into text by a cast in its own SQL, and why no cast that somebody added runs there. An ordinary value (a number, a
# time, a row) is read as it is and made a text in Python.
_BY_CAST = {
    "a name: PostgreSQL has this cast itself, and a second one of the pair cannot be made": {
        "a.attname", "c.relname", "e.enumlabel", "n.nspname", "pc.relname", "pp.nspname", "pg_catalog.unnest(pg_catalog.current_schemas(false))"},
    "a type of the catalogs' own columns: an added cast from it ends the run (_CATALOG_TYPES)": {
        "p.oid", "r.ev_action", "p.proargmodes", "i.inhparent::regclass", "i.inhrelid::regclass", "g.tgrelid::regclass", "w.ev_class::regclass"},
    "a value of the application's: the query is read for hidden code before it is sent (functions.Reader.rows)": {"(%s)"},
    "a text of PostgreSQL's own that is compared, not sent": {"$1", "$2"}}


def test_the_tool_makes_no_text_of_an_ordinary_value_by_a_cast() -> None:
    found = set()
    for _, t in _strings_of_the_source():
        for m in re.finditer(r"(?i)::\s*(?:(?:pg_catalog\.)?(?:text|varchar)\b|%s)", t):
            head = t[:m.start()]
            if head.endswith(")"):  # back to the parenthesis that opens it, and the name in front
                i, deep = len(head) - 1, 0
                while i >= 0:
                    deep += {")": 1, "(": -1}.get(head[i], 0)
                    if deep == 0:
                        break
                    i -= 1
                found.add(re.search(r"[\w.]*$", head[:i]).group() + head[i:])
            else:
                found.add(re.search(r"[\w.$%]*(?:::\w+)?$", head).group())
        assert not re.search(r"(?i)\bcast\s*\([^()]*\bas\s+(?:pg_catalog\.)?text\b", t) or "pg_" not in t, t
    assert found <= set().union(*_BY_CAST.values()), found - set().union(*_BY_CAST.values())


@pytest.mark.parametrize("units,runs", [
    ({"f": "set local search_path = util, app; select helper(1)"}, True),
    ({"f": "select helper(1)", "g": "select set_config('search_path', 'util', true)"}, True),
    ({"f": "select helper(1)", "g": "select set_config('timezone', 'UTC', true)"}, False)])
def test_a_search_path_set_in_a_text_may_lead_a_name_to_a_schema_not_read(units: dict, runs: bool) -> None:
    from sqlverify import pg_builtins
    got = pg_builtins.unit_reasons(_tcat({"helper": "select 1", **units}), target=True)["f"]
    assert any("util.helper" in x for x in got) is runs, got


def test_a_routine_that_runs_a_statement_given_to_it_as_text_is_not_called_on_a_target() -> None:
    from sqlverify import pg_builtins
    names = ["query_to_xml", "table_to_xml", "pg_input_is_valid", "ts_stat", "crosstab"]
    cat = _tcat({**{"u_" + n: "select %s('x', 'y')" % n for n in names}, "u_dot": "select ('x'::text).crosstab"}, **{n: [("pg_catalog", "")] for n in names})
    cat.steady_routines |= {("pg_catalog", n) for n in names}  # PostgreSQL declares them STABLE
    got = pg_builtins.unit_reasons(cat, target=True)
    assert all(any("that a text given to it names" in x for x in got["u_" + n])
               for n in names) and any("crosstab" in x for x in got["u_dot"]), got


@pytest.mark.parametrize("where, left", [([("public", "")], True), ([("public", "citext" + sources.WRITTEN)], True),
                                         ([("public", "citext")], False), ([], False)])
def test_an_overload_that_no_one_read_beside_a_built_in_is_also_seen_behind_a_dot(where: list, left: bool) -> None:
    cat = _tcat({"named": "select upper(t) from t", "dotted": "select (t).upper from t"}, upper=[("pg_catalog", ""), *where])
    got = pg_builtins.unit_reasons(cat)
    assert bool(got["named"]) is left and bool(got["dotted"]) is left, got


# ---------------------------------------------------------------- the gate: both sides stated to be copies, or catalogs only

class _CatalogsOnly:
    """An engine that gives its catalogs, and fails the test at whatever else it is asked for."""
    supports_effects = True
    boolean_note = None
    version = "1"
    length_semantics = ""
    session: dict = {}

    def __init__(self, engine: str, cat: Catalog) -> None:
        self.engine, self.cat, self.asked = engine, cat, []

    def catalog(self, schemas: list) -> Catalog:
        self.asked.append("catalog")
        return self.cat

    def effects_catalog(self, cat: Catalog) -> None:
        cat.effects_read = True

    def make_read_only(self, side: str = "source") -> str:
        return ""

    def default_schemas(self) -> list:
        return list(self.cat.schemas)

    def schema_names(self) -> list:
        return []

    def same_database(self, other: Any) -> bool:
        return False

    def close(self) -> None:
        self.asked.append("close")

    def __getattr__(self, name: str) -> Any:
        if name in ("run", "read", "stream", "raw_stream", "run_rolled_back", "run_rows_rolled_back", "call_sql",
                    "effects_begin", "effects_exec", "sequence_values"):
            self.asked.append(name)
            raise AssertionError("asked for %s before both sides were stated to be copies" % name)
        raise AttributeError(name)


def _two_sides(monkeypatch: pytest.MonkeyPatch, source: str = "oracle") -> list:
    """A source and a target with a table, two views and two functions, one view and one function of them only on the
    source, and a procedure; `runner.connect` gives them."""
    from sqlverify import runner
    from sqlverify.engines.base import Column, Table, View
    out = []
    for engine, sch in ((source, "APP"), ("postgres", "app2")):
        c = Catalog(schemas=[sch])
        t = Table(sch, "ITEM" if engine == "oracle" else "item", [Column("ID", "NUMBER")])
        c.tables[t.key] = t
        for name in ("v_item", "v_old")[:2 if not out else 1]:
            v = View(sch, name, "SELECT id FROM item")
            c.views[v.key], c.view_deps[v.key] = v, {t.key}
        for name in ("f_one", "f_old")[:2 if not out else 1]:
            text = "FUNCTION %s(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;" % name if engine == "oracle" else \
                "select p"
            c.functions.append(_fn(name, [("p", "NUMBER" if engine == "oracle" else "numeric")], "NUMBER" if engine ==
                                   "oracle" else "numeric", source=text, schema=sch))
            c.functions[-1].language = "plsql" if engine == "oracle" else "sql"
            c.units[name] = text
        out.append(_CatalogsOnly(engine, c))
    given = iter(out)
    monkeypatch.setattr(runner, "connect", lambda ep: next(given))
    return out


@pytest.mark.parametrize("source", ["oracle", "postgres"])
@pytest.mark.parametrize("extra", [[], ["--source-is-a-copy"], ["--target-is-a-copy"], ["--objects", "views"],
                                   ["--objects", "functions"], ["--only", "one"], ["--exclude", "one"],
                                   ["--model-mode"], ["--write-acceptance", "a.toml"], ["--call-timeout", "5"],
                                   ["--time-zone", "+05:30"], ["--verbose"]])
def test_without_both_statements_only_the_catalogs_are_read(extra: list, source: str, tmp_path: Any,
                                                            monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture) -> None:
    import os
    import shlex
    sides = _two_sides(monkeypatch, source)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", "x1y2z3")
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", "x1y2z3")
    base = ["--source", "oracle://A@h:1521/S" if source == "oracle" else "postgresql://a@h:1/s?schema=APP", "--target",
            "postgresql://a@h:5432/d?schema=app2", "--out", "o"]
    assert cli.main(base + extra) == 2
    assert [e.asked for e in sides] == [["catalog", "close"]] * 2
    shown = capsys.readouterr().out
    res = json.load(open("o/report.json", encoding="utf-8"))
    md = open("o/report.md", encoding="utf-8").read()
    kinds = [x["kind"] for x in res["catalogs_only"]["would_compare"]]
    views, fns = "functions" not in extra, "views" not in extra
    one = "--only" in extra or "--exclude" in extra
    assert kinds == ["view"] * (views and "--only" not in extra) + ["function"] * (fns and "--exclude" not in extra)
    assert res["objects"] == [] and res["exit_code"] == 2 and res["signoff"]["clean"] is False
    left = {(x["kind"], x["name"]): x["reason"] for x in res["left_out"]}
    assert (("view", "v_old") in left) == views and (("function", "f_old") in left) == fns, (left, one)
    not_given = [o for o in ("--source-is-a-copy", "--target-is-a-copy") if o not in extra]
    assert res["catalogs_only"]["not_stated"] == not_given
    line = "sqlverify " + shlex.join(base + extra + not_given)
    for text in (shown, md):
        assert line in text and "Nothing was compared" in md and "never production" in text
        assert "would be compared: %s;" % (", ".join("1 " + k for k in kinds) or "no object") in text, text
    assert "**Not clean for sign-off; %d object" % len(left) in md and "x1y2z3" not in md + shown
    last = shown.strip().splitlines()[-1]
    assert last.startswith("sqlverify: Not clean for sign-off; %d object" % len(left)) and "exit code 2" in last
    assert "nothing was compared: only the catalogs were read, because %s" % " and ".join(not_given) in \
        res["exit_code_meaning"]
    assert not os.path.exists("a.toml")
    assert cli.main(base + ["--source-is-a-copy", "--target-is-a-copy", "--previous", "o/report.json"]) == 2
    assert "read the catalogs only: it holds no verdicts" in capsys.readouterr().err


def test_the_gate_opens_with_both_statements_and_a_plan_reads_the_rows_without_them(monkeypatch: pytest.MonkeyPatch,
                                                                                   tmp_path: Any) -> None:
    from sqlverify import runner
    from sqlverify.endpoint import Endpoint
    src, tgt = (Endpoint(e, "h", 1, "u", "p", "d", []) for e in ("oracle", "postgres"))
    for s, opens in ((runner.Settings(), False), (runner.Settings(source_is_a_copy=True), False),
                     (runner.Settings(copy_rows=True), False), (runner.Settings(plan_only=True, copy_rows=True), False),
                     (runner.Settings(plan_only=True), True),
                     (runner.Settings(source_is_a_copy=True, target_is_a_copy=True), True)):
        sides = _two_sides(monkeypatch)
        read: list = []

        def verify(*a: Any, **k: Any) -> dict:
            read.append(1)
            raise runner.CannotRun("the rows were asked for")
        monkeypatch.setattr(runner.rows, "verify_tables", verify)
        monkeypatch.setattr(runner.rows, "copy_tables", verify)
        if opens:
            with pytest.raises(runner.CannotRun, match="the rows were asked for"):
                runner.run(src, tgt, s)
        else:
            assert runner.run(src, tgt, s)["exit_code"] == 2 and sides[0].asked == ["catalog", "close"]
        assert bool(read) == opens, s
    with pytest.raises(runner.CannotRun, match="copies"):
        runner.run(src, tgt, runner.Settings(effects=True))


@pytest.mark.parametrize("verdicts,left,first,meaning", [
    (["SAME", "SAME"], 3, "Clean for sign-off for the 2 objects compared; 3 objects were left out and are not covered",
     "nothing differs; 3 objects were left out and are not covered"),
    (["SAME"], 1, "Clean for sign-off for the 1 object compared; 1 object was left out and is not covered",
     "nothing differs; 1 object was left out and is not covered"),
    (["SAME"], 0, "Clean for sign-off", "nothing differs"),
    (["SAME", "DIFFERENT"], 2, "Not clean for sign-off; 2 objects were left out and are not covered",
     "1 objects differ; 2 objects were left out and are not covered")])
def test_the_headline_says_what_the_result_is_not_about(verdicts: list, left: int, first: str, meaning: str) -> None:
    from sqlverify import runner, signoff
    res: dict = {"tool": {"name": "sqlverify", "version": "0"}, "started": "2026-01-01", "finished": "2026-01-01",
                 "settings": {"objects": ["views", "functions"]}, "could_not": [], "rules_in_force": [],
                 "source": {"endpoint": "s", "version": "1"}, "target": {"endpoint": "t", "version": "1"},
                 "objects": [{"kind": "view", "name": "v%d" % i, "verdict": v, "verdict_text": v}
                             for i, v in enumerate(verdicts)],
                 "left_out": [{"kind": "view", "name": "x%d" % i, "reason": "r"} for i in range(left)]}
    runner._summarise(res)
    signoff.finish(res, runner.Settings())
    differs = "DIFFERENT" in verdicts
    assert res["exit_code"] == int(differs) and res["signoff"]["clean"] is not differs
    assert res["exit_code_meaning"] == res["signoff"]["exit_code_meaning"] == meaning
    assert "\n".join(report._signoff(res)).startswith("## Sign-off summary\n\n**%s.**" % first)
    line = cli.summary_line(res, "o")
    assert line.startswith("sqlverify: %s: " % first) if left else line.startswith("sqlverify: 1 views compared; 0")


# ---------------------------------------------------------------- what the readers of texts missed

def _reacher(cat: Catalog, engine: str) -> Any:
    from sqlverify import effects
    return effects.Reacher(type("E", (), {"engine": engine, "read_only": False})(), cat)


def _with_table(engine: str, *triggers: tuple, units: dict | None = None, views: tuple = ()) -> Catalog:
    """A table T (id, a) of the application, views on it, units, and triggers (table, timing, text)."""
    from sqlverify.engines.base import Column, Table, Trigger, View
    cat = _cat(units=units) if engine == "oracle" else _tcat(units or {})
    cat.tables[("app", "t")] = Table("app", "t", [Column("id", "int"), Column("a", "int")])
    for v in views:
        cat.views[("app", v)] = View("app", v, "select id, a from t")
    for i, (tab, timing, text) in enumerate(triggers):
        cat.triggers.append(Trigger("app", "g%d" % i, ("app", tab), timing, "INSERT OR UPDATE OR DELETE", "ROW", True, text))
    return cat


@pytest.mark.parametrize("engine,statement", [
    ("oracle", "update (select id, a from t) set a = 1;"), ("oracle", "delete (select id, a from t) where id = 1;"),
    ("oracle", "delete from (select id, a from t) where id = 1;"), ("oracle", "delete from (t) where id = 1;"),
    ("oracle", "insert into (select id, a from t) values (5, 1);"), ("oracle", "update t partition (p1) set a = 1;"),
    ("oracle", "update only (v) set a = 1;"), ("oracle", "update (t) set a = 1 where id = 1;"),
    ("oracle", "merge into (select id, a from t) z using dual on (z.id = 1) when matched then update set z.a = 2;"),
    ("oracle", "insert into table(select ns from v where id = 1) values (5);"),
    ("oracle", "insert all into (select id, a from t) values (1, 2) select 1 from dual;"),
    ("oracle", "delete table(select ns from v where id = 1);"), ("oracle", "delete the (select ns from v);"),
    ("oracle", "update/**/\"T\" subpartition for (3) x set x.a = 1;"),
    ("postgres", "update only (app.t) set a = 1 where id = 1;"), ("postgres", "update app.t * set a = 1 where id = 1;"),
    ("postgres", "delete from only (app.t) where id = 1;"),
    ("postgres", "merge into only app.t t using (select 1 id) s on s.id = t.id when matched then update set a = 1;"),
    ("postgres", "with u as (update only(app.t) set a = 1 returning id) select id from u;")])
def test_a_write_whose_table_is_not_found_leaves_the_routine_out(engine: str, statement: str) -> None:
    head = "PROCEDURE p IS BEGIN %s END;" if engine == "oracle" else "begin %s end"
    got = _reacher(_with_table(engine), engine).read(head % statement, "app")
    assert got["changes"] and any("the table it writes is not found" in x for x in got["unknown"]), got
    assert any(x in ("INSERT", "UPDATE", "DELETE", "MERGE") for x in sources.direct_reasons(head % statement, engine))


@pytest.mark.parametrize("engine,statement", [
    ("oracle", "update t set a = 1; update t x set x.a = 1; update app.t x set a = 1; delete t; delete t where id = 1; "
               "delete from t x where x.id = 1; insert into t values (1, 2); insert into t partition (p) values (1, 2); "
               "insert first when 1 = 1 then into t values (1, 2) else into t (id) values (3) select 1 from dual;"),
    ("oracle", "merge into t z using dual on (z.id = 1) when matched then update set z.a = 2 delete where z.a = 3 when "
               "not matched then insert (id) values (1);"),
    ("oracle", "for r in (select id from t for update) loop update t set a = 1 where current of c; end loop; select id "
               "into x from t where id = 1 for update of a nowait; names.delete; names.delete(3); if updating then null; "
               "end if; delete from t;"),
    ("oracle", "cursor c is select a from t for update skip locked; forall i in 1..3 save exceptions update t set a = 1 "
               "where id = z(i); delete from t returning id bulk collect into z;"),
    ("postgres", "update t set a = 1; update only t set a = 1; update only app.t as x set (a, id) = (1, 2); delete from t; "
                 "delete from only t; delete from t * where id = 1; insert into t values (1, 2) on conflict (id) do "
                 "update set a = excluded.a;"),
    ("postgres", "merge into t using s on true when matched and s.a > 1 then delete when matched then update set a = 1 "
                 "when not matched then insert values (1, 2);"),
    ("postgres", "perform 1 from t for update; perform 1 from t for no key update of t skip locked; for r in select id "
                 "from t for update loop null; end loop; if tg_op = 'UPDATE' then null; end if; h := delete(h, 'a'); "
                 "delete from t using u where t.id = u.id;")])
def test_a_write_whose_table_is_found_says_nothing_more(engine: str, statement: str) -> None:
    from sqlverify import writes
    head = "PROCEDURE p IS BEGIN %s END;" if engine == "oracle" else "begin %s end"
    assert writes.unplaced_writes(head % statement, engine) == []
    assert _reacher(_with_table(engine), engine).read(head % statement, "app")["unknown"] == []


@pytest.mark.parametrize("engine", ["oracle", "postgres"])
@pytest.mark.parametrize("statement,events,told", [
    ("update v set a = 1;", "INSERT", True), ("delete from v;", "INSERT OR UPDATE", True), ("update v set a = 1;", "UPDATE", False),
    ("insert into v values (1);", "INSERT", False), ("insert into v values (1); update v set a = 1;", "INSERT", True)])
def test_a_view_written_by_an_event_its_trigger_does_not_fire_on_leaves_the_routine_out(engine: str, statement: str, events: str,
                                                                                       told: bool) -> None:
    text = ("TRIGGER g INSTEAD OF %s ON v FOR EACH ROW BEGIN NULL; END;" if engine == "oracle" else "begin /* %s */ return new; end")
    cat = _with_table(engine, ("v", "INSTEAD OF", text % events), units={}, views=("v",))
    cat.triggers[-1].events = events
    body = "PROCEDURE p IS BEGIN %s END;" if engine == "oracle" else "begin %s end"
    got = _reacher(cat, engine).read(body % statement, "app")["unknown"]
    assert any("by an event on which its INSTEAD OF trigger does not fire" in x for x in got) is told, got


@pytest.mark.parametrize("config,body,told", [
    (["search_path=oth, app"], "update t set a = 1;", True), (["search_path=app, oth"], "update t set a = 1;", False),
    (["search_path=oth"], "update app.t set a = 1;", False), (["search_path=oth, app"], "update u set a = 1;", False),
    (["search_path=oth, app"], "perform g();", True), ([], "set local search_path = oth; update t set a = 1;", True),
    ([], "update t set a = 1;", False)])
def test_a_write_that_a_search_path_may_lead_elsewhere_leaves_the_routine_out(config: list, body: str, told: bool) -> None:
    from sqlverify.engines.base import Table
    cat = _tcat({"f": "begin %s end" % body, "g": "begin update t set a = 1; end"})
    cat.tables = {("app", "t"): Table("app", "t"), ("app", "u"): Table("app", "u")}
    cat.same_names = {"t": {"app", "oth"}}  # type: ignore[attr-defined]
    next(f for f in cat.functions if f.name == "f").config = config
    got = _reacher(cat, "postgres").read(cat.units["f"], "app", name="f")["unknown"]
    assert any("a search_path may lead to a table of that name" in x for x in got) is told, got


@pytest.mark.parametrize("engine", ["oracle", "postgres"])
def test_what_the_trigger_of_a_view_calls_is_read(engine: str) -> None:
    logs = COMMITS % "log_it" if engine == "oracle" else "begin perform dblink_exec('x', 'y'); end"
    text = "TRIGGER g INSTEAD OF UPDATE ON v FOR EACH ROW BEGIN log_it('x'); END;" if engine == "oracle" else \
        "begin perform log_it('x'); return new; end"
    cat = _with_table(engine, ("v", "INSTEAD OF", text), units={"log_it": logs}, views=("v",))
    body = "PROCEDURE p IS BEGIN update v set a = 1; END;" if engine == "oracle" else "begin update v set a = 1; end"
    why = _reacher(cat, engine).read(body, "app")["forbidden"]
    assert any(x in r for r in why for x in ("COMMIT", "dblink")), why


def test_rows_kept_by_log_errors_leave_the_routine_out() -> None:
    from sqlverify import writes
    for text in ("insert into t select id, 1 from s log errors into err$_t reject limit unlimited;",
                 "delete from t where id = 1 LOG /* x */\n ERRORS;"):
        assert any("LOG ERRORS" in r for r in writes.forbidden("PROCEDURE p IS BEGIN %s END;" % text, "oracle")), text
    assert writes.forbidden("PROCEDURE p IS log errors_t; BEGIN insert into log values ('log errors'); END;", "oracle") == []


@pytest.mark.parametrize("user,any_trigger,direct,told", [
    ("READER", 0, [], {"t", "u"}), ("READER", 0, ["T"], {"u"}), ("READER", 1, [], set()), ("APP", 0, [], set())])
def test_triggers_that_the_account_cannot_see_are_unknown(user: str, any_trigger: int, direct: list, told: set) -> None:
    from sqlverify.engines.base import Table
    cat = _cat()
    cat.tables = {("app", n): Table("APP", n.upper()) for n in ("t", "u")}
    eng = object.__new__(OracleEngine)

    def run(sql: str, *a: Any, **k: Any) -> Result:
        if "FROM sys.dual" in sql:
            return Result(rows=[[user]])
        return Result(rows=[["APP", x] for x in direct] if "all_tab_privs" in sql else [["CREATE ANY TRIGGER"]] * any_trigger)
    eng.run = run  # type: ignore[method-assign]
    eng._unseen_triggers(cat, "('APP')")
    assert {k[1] for k, f in cat.facts.items() if f.unseen_triggers} == told
    for name in ("t", "u"):
        why = _reacher(cat, "oracle").read("PROCEDURE p IS BEGIN update %s set a = 1; END;" % name, "app")["forbidden"]
        assert any("SYS.DBA_TRIGGERS" in x for x in why) == (name in told), (name, why)


@pytest.mark.parametrize("call", ["ty.g()", "\"TY\".g()", "ty/* c */ . g ( )", "app.ty.g()"])
def test_a_static_method_called_in_a_view_is_a_call(call: str) -> None:
    ty = "TYPE ty AS OBJECT (a NUMBER, STATIC FUNCTION g RETURN NUMBER);\nTYPE BODY ty IS STATIC FUNCTION g RETURN " \
         "NUMBER IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN COMMIT; RETURN 1; END; END;"
    f = "FUNCTION f RETURN NUMBER IS BEGIN SELECT MAX(z) INTO x FROM v; RETURN x; END;"
    pk = _solo("RETURN %s;" % call)
    for text in ("SELECT id, %s z FROM item", "SELECT id, CASE WHEN id > 0 THEN %s END z FROM item",
                 "SELECT id, 1 z FROM item WHERE %s > 0", "SELECT id, solo.g(1) z FROM item"):
        cat = _seen({"TY": ty, "F": f}, {("F", "FUNCTION"): [("V", "VIEW")], ("V", "VIEW"): [("TY", "TYPE")]},
                    {"TY": ["TYPE", "TYPE BODY"], "F": ["FUNCTION"], "V": ["VIEW"]},
                    views={"V": text % call if "%s" in text else text}, own=True)
        cat.packages[pk.key] = pk
        spec, body = ty.split("\n")
        cat.unread.texts.update({("APP", "TY", "TYPE"): spec, ("APP", "TY", "TYPE BODY"): body})
        cat.unread.objects[("APP", "SOLO")] = {"PACKAGE": "VALID", "PACKAGE BODY": "VALID"}
        cat.unread.texts.update({("APP", "SOLO", "PACKAGE"): pk.spec, ("APP", "SOLO", "PACKAGE BODY"): pk.body})
        assert set(packages.views_that_run(cat)) == {"v"} and "autonomous" in packages.views_that_run(cat)["v"], text
        assert _reasons_of(cat, "f"), text


@pytest.mark.parametrize("depth", [1, 2, 3, 4, 7])
@pytest.mark.parametrize("engine", ["oracle", "postgres"])
def test_a_reason_is_not_lost_on_a_long_way(engine: str, depth: int) -> None:
    from sqlverify.engines.base import View
    pad = "customer_account_summary_of_the_month"
    acts = "PRAGMA AUTONOMOUS_TRANSACTION; BEGIN COMMIT; RETURN 1; END;"
    units = {"f0_" + pad: "FUNCTION f0_%s RETURN NUMBER IS %s" % (pad, acts) if engine == "oracle" else
             "begin perform dblink_exec('x', 'y'); return 1; end"}
    views = {}
    for d in range(1, depth + 1):
        views["v%d_%s" % (d, pad)] = "select id, f%d_%s() as z from item" % (d - 1, pad)
        q = "select max(z) into x from v%d_%s; return x; end;" % (d, pad)
        units["f%d_%s" % (d, pad)] = "FUNCTION f%d_%s RETURN NUMBER IS x NUMBER; BEGIN %s" % (d, pad, q) \
            if engine == "oracle" else "declare x int; begin " + q
    cat = _cat(units=units) if engine == "oracle" else _tcat(units)
    for n, t in views.items():
        cat.views[("app", n)] = View("app", n, t)
    runs = packages.views_that_run(cat) if engine == "oracle" else pg_builtins.views_that_run(cat)
    assert set(runs) == set(views)
    if engine == "oracle":
        assert _reasons_of(cat, "f%d_%s" % (depth, pad))


def test_a_name_behind_its_schema_is_no_word_of_the_grammar() -> None:
    words = ("normalize position values overlay extract row check coalesce trim time user hash list range").split()
    cat = _tcat({**{w: "begin perform dblink_exec('x', 'y'); return 1; end" for w in words},
                 **{"f_" + w: "begin return app.%s('a'); end" % w for w in words},
                 **{"o_" + w: "begin return (select id from t order by app . %s (id) limit 1); end" % w for w in words},
                 **{"n_" + w: "begin return %s(a from b); end" % w for w in words[:9]}})
    got = sources.closure(cat, "postgres")
    assert [w for w in words if not got["f_" + w] or not got["o_" + w]] == []
    assert [w for w in words[:9] if not got["n_" + w]] == []  # nor without it, where a function has that name


@pytest.mark.parametrize("name,ext", [("uuid_generate_v4", "uuid-ossp"), ("uuid_generate_v1", "uuid-ossp"),
                                      ("gen_salt", "pgcrypto"), ("gen_random_bytes", "pgcrypto"),
                                      ("normal_rand", "tablefunc")])
def test_random_values_of_an_extension_change_nothing_on_the_target(name: str, ext: str) -> None:
    for sch in ("public", "app"):
        cat = _tcat({"f": "begin return %s(8)::text; end" % name, "g": "begin return %s.%s(8)::text; end" % (sch, name)},
                    **{name: [(sch, ext)]})
        got = pg_builtins.unit_reasons(cat, target=True)
        assert got == {"f": [], "g": []}, got
        cat = _tcat({"f": "begin return %s(8)::text; end" % name}, **{name: [("public", "")]})
        assert pg_builtins.unit_reasons(cat, target=True)["f"]  # a function of that name that is no extension's


# ---------------------------------------------------------------- 0.4.2, Oracle: an operator in a trigger, a log of a view

@pytest.mark.parametrize("sql,known,told", [
    ("SELECT is_json(1) INTO v FROM dual;", None, "uses IS_JSON"), ("INSERT INTO log (x) VALUES (app.op_x(1));", None, "APP.OP_X"),
    ("INSERT INTO log (x) VALUES (NVL(TO_CHAR(:new.a), 'x')); dbms_output.put_line('x');", None, ""),
    ("SELECT helper(1) INTO v FROM dual; IF v > 0 THEN raise_application_error(-20001, 'no'); END IF;", None, ""),
    ("v := is_json(1);", None, ""), ("SELECT is_json(1) INTO v FROM dual;", [], ""),
    ("SELECT is_json(1) INTO v FROM dual;", [("APP", "IS_JSON", "OPERATOR", "")], "uses APP.IS_JSON (operator)")])
def test_an_operator_that_a_trigger_may_use_is_told(sql: str, known: list | None, told: str) -> None:
    """DEBUG ANY PROCEDURE shows a trigger's text, but not what it uses, nor an operator; DBA_OBJECTS does (known)."""
    cat = _seen({}, {}, {"LOG": ["TABLE"], "HELPER": ["FUNCTION"]}, own=True)
    text = "TRIGGER tg BEFORE INSERT ON t FOR EACH ROW DECLARE v NUMBER; BEGIN %s END;" % sql
    cat.unread.texts[("APP", "TG", "TRIGGER")] = text
    if known is not None:
        cat.unread.refs[("APP", "TG", "TRIGGER")] = known
    got = cat.unread.of_unit("tg", ("TRIGGER",), text) + [w for n, w in cat.unread.names().items() if n in text]
    assert (told in " ".join(got)) if told else not got, got


def _served(rows: dict, user: str = "APP", dba: bool = False) -> dict:
    """What `_server_writes` says of the tables T, P and Q; rows: a word of the query -> what it returns."""
    from sqlverify.engines.base import Table
    from sqlverify.engines.oracle import OracleEngine
    eng = OracleEngine.__new__(OracleEngine)

    def run(sql: str, *a: Any, **k: Any) -> Result:
        if "sys.dba_" in sql and not dba:
            return Result(error="ORA-00942")
        if "SELECT USER" in sql:
            return Result(rows=[(user,)])
        return Result(rows=next((v for w, v in rows.items() if w in sql), []))
    eng.run = run  # type: ignore[method-assign]
    cat = Catalog(schemas=["APP"])
    cat.tables = {("app", n.lower()): Table("APP", n) for n in "TPQ"}
    eng._server_writes(cat, "('APP')")
    return {k[1]: f.server_writes for k, f in cat.facts.items() if f.server_writes}


LOG_OF_T = {"_mview_logs": [("APP", "T", "MLOG$_T")]}


@pytest.mark.parametrize("rows,user,dba,told", [
    (LOG_OF_T, "APP", False, {}), ({**LOG_OF_T, "_triggers WHERE": [("APP", "MLOG$_T")]}, "APP", False, {"t": "has a trigger"}),
    ({**LOG_OF_T, "_ind_exp": [("APP", "MLOG$_T", '"APP"."ACT"("ID")')]}, "APP", False, {"t": "has an index on a function"}),
    ({**LOG_OF_T, "_ind_exp": [("APP", "MLOG$_T", 'UPPER("ID")')]}, "APP", False, {}),
    (LOG_OF_T, "READER", False, {"t": "cannot see what hangs on it"}), (LOG_OF_T, "READER", True, {}),
    ({"internal": [("T", "MVIEW LOG")]}, "READER", False, {"t": "a table that this account cannot see (mview log)"}),
    ({"nested =": [], "_all_tables": [("APP", "LOG$T")], "_triggers WHERE": [("APP", "LOG$T")]}, "APP", False, {}),
    ({"_triggers WHERE": [("APP", "MLOG$_X")]}, "APP", False, {n: "does not say with which table" for n in "tpq"}),
    ({"REFERENCE": [("APP", "P", "APP", "Q")], "_ind_exp": [("APP", "Q", '"APP"."ACT"("ID")')]}, "APP", False, {"p": "APP.Q"}),
    ({"REFERENCE": [("APP", "P", "APP", "Q")], "_triggers WHERE": [("APP", "Q")]}, "APP", False, {}),
    ({"REFERENCE": [("APP", "P", "APP", "Q")], "_mview_logs": [("APP", "Q", "MLOG$_Q")], "_triggers WHERE": [("APP", "MLOG$_Q")]},
     "APP", False, {"p": "MLOG$_Q", "q": "MLOG$_Q"}),
    ({"'STATEMENT'": [("APP", "T", "APP", "MS")], "_triggers WHERE": [("APP", "MS")]}, "APP", False, {"t": "refreshed on statement"}),
    ({"'VECTOR'": [("APP", "T", "OTHER", "VECTOR$I$%")]}, "APP", False, {"t": "cannot see what hangs on it"}),
    ({"'VECTOR'": [("APP", "T", "OTHER", "VECTOR$I$%")]}, "APP", True, {}),
    ({"'VECTOR'": [("APP", "T", "OTHER", "VECTOR$I$%")], "_triggers WHERE": [("OTHER", "VECTOR$I$7_8")]}, "APP", True, {"t": "a trigger"}),
    ({"RESERV": [("APP", "T", "SYS_RESERVJRNL_7")], "_mview_logs": [("APP", "SYS_RESERVJRNL_7", "MLOG$_J")],
      "_triggers WHERE": [("APP", "MLOG$_J")]}, "APP", False, {"t": "MLOG$_J", "sys_reservjrnl_7": "MLOG$_J"}),
    ({"RESERV": [("APP", "T", "SYS_RESERVJRNL_7")]}, "APP", False, {}),
    ({"CDRTS$": [("APP", "T", "DT$_T")], "_triggers WHERE": [("APP", "DT$_T")]}, "APP", False, {"t": "of deleted rows"}),
    ({"_source_ae": [("APP", "X", "TRIGGER x BEFORE INSERT ON T FORWARD "), ("APP", "X", "CROSSEDITION BEGIN NULL; END;")]}, "APP", False,
     {"t": "the crossedition trigger APP.X"}),
    ({"_source_ae": [("APP", "X", "TRIGGER x BEFORE INSERT ON t BEGIN NULL; END;")], "all_editions": [("A",), ("B",)]}, "APP", False, {}),
    ({"all_editions": [("A",), ("B",)]}, "READER", False, {n: "GRANT READ ON SYS.DBA_SOURCE_AE" for n in "tpq"}),
    ({"all_editions": [("A",), ("B",)]}, "READER", True, {}), ({"all_editions": [("A",)]}, "READER", False, {}),
    ({"'VECTOR'": [("APP", "T", "APP", "VECTOR$I$1")], "_triggers WHERE": [("APP", "VECTOR$I$1")]}, "APP", False, {"t": "vector index"})])
def test_what_hangs_on_a_table_that_the_server_writes_is_told(rows: dict, user: str, dba: bool, told: dict) -> None:
    got = _served(rows, user, dba)
    assert set(got) == set(told) and all(w in got[k] for k, w in told.items()), got


def test_what_writes_such_a_table_is_left_out() -> None:
    from sqlverify.engines.base import TableFacts
    cat = _with_table("oracle")
    key = next(iter(cat.tables))
    text = "PROCEDURE p IS BEGIN INSERT INTO %s VALUES (1); END;" % key[1]
    assert not _reacher(cat, "oracle").read(text, "app")["forbidden"]
    cat.facts.setdefault(key, TableFacts()).server_writes = "writes X, and with it"
    assert "writes X" in _reacher(cat, "oracle").read(text, "app")["forbidden"][0]


@pytest.mark.parametrize("text,own,told", [
    ("x := UPDATEXML(x, '/a[document(\"/ora' || 'db/A/V\")]', 'q');", (), True), ("x := UPDATEXML(x, '/a/b', p_v);", (), False),
    ("x := UPDATEXML(x, '/a', 'q', '/b' || p, 'r');", (), True), ("x := APPENDCHILDXML(x, p_path, y);", (), True),
    ("x := INSERTCHILDXMLBEFORE(x, p_path, 'c', y);", (), True),
    ("x := INSERTCHILDXMLAFTER(x, '/a', 'c[' || p || ']', y);", (), True), ("x := INSERTCHILDXML(x, '/a', '@c', p_v);", (), False),
    ("x := UPDATEXML(x, '/a/b', p_v, '/a/c', p_w, 'xmlns=\"u\"');", (), False), ("x := DELETEXML(x, '/a/b');", (), False),
    ("SELECT XMLQUERY(q'[(\"'\", fn:collection(\"or&#97;db:/A/V\"))]' RETURNING CONTENT) INTO x FROM dual;", (), True),
    ("SELECT XMLQUERY(q'[(\"'\", /a/b)]' PASSING y RETURNING CONTENT) INTO x FROM dual;", (), False),
    ("x := etl.transform(1);", ("etl",), False), ("x := app.transform(1);", ("transform",), False),
    ("x := app.etl.transform(1);", ("etl",), False), ("x := app.transform(1);", (), True), ("x := t.etl.transform(1);", ("etl",), True),
    ("TYPE BODY tb IS MEMBER FUNCTION g RETURN NUMBER IS BEGIN v := x.EXTRACT(p); END; END;", ("x",), True),  # x: perhaps inherited
    ("-- a word\nCREATE OR REPLACE /* b */ TYPE BODY \"tb\" AS MEMBER FUNCTION g RETURN NUMBER IS BEGIN v := x.EXTRACT(p); END; END;", ("x",), True),
    ("CREATE OR REPLACE NONEDITIONABLE TYPE tb FORCE UNDER ta (g NUMBER); v := x.EXTRACT(p);", ("x",), True),
    ("TYPE BODY tb IS MEMBER FUNCTION g RETURN NUMBER IS BEGIN v := x.EXTRACT('/a/b'); END; END;", ("x",), False),
    ("FUNCTION f RETURN NUMBER IS BEGIN v := x.EXTRACT(p); END;", ("x",), False),
    ("etl XMLTYPE; x := etl.transform(y);", ("etl",), True), ("app XMLTYPE; x := app.transform(y);", ("transform",), True),
    ("PACKAGE BODY app.etl IS FUNCTION g RETURN NUMBER IS BEGIN RETURN etl.transform(1); END; END etl;", ("etl",), False)])
def test_what_reads_by_an_address_in_a_text_of_oracle(text: str, own: tuple, told: bool) -> None:
    assert bool(builtins._by_address(text, set(own), {"app"})) == told


@pytest.mark.parametrize("sql,refs,told", [
    ("SELECT app.a FROM app", {("W", "VIEW"): [("APP", "TABLE")]}, False),
    ("SELECT app.a FROM app", {("W", "VIEW"): [("A", "FUNCTION")]}, True),  # an object that the account does not see
    ("SELECT app.a FROM app", {}, True), ("SELECT app.a(1) FROM app", {("W", "VIEW"): [("APP", "TABLE")]}, True)])
def test_a_column_of_what_is_named_like_the_schema_is_no_object(sql: str, refs: dict, told: bool) -> None:
    cat = _seen({}, refs, {"APP": ["TABLE"]}, {"W": sql}, own=True)
    assert ("names APP.A" in packages.views_that_run(cat).get("w", "")) == told


@pytest.mark.parametrize("ref,why", [
    (("SYS", "SYS_IXMLAGG", "FUNCTION"), ""), (("SYS", "SYS_NT_COLLECT_IMP", "TYPE"), ""), (("SYS", "XQSEQUENCEFROMXMLTYPE", "FUNCTION"), ""),
    (("APP", "EMAIL", "DOMAIN"), ""), (("SYS", "OTHER_F", "FUNCTION"), "not on the list"), (("SYS", "OTHER_T", "TYPE"), "not on the list"),
    (("APP", "SYS_IXMLAGG", "FUNCTION"), "whose text this account cannot see"), (("OTH", "SYS_NT_COLLECT", "FUNCTION"), "not read"),
    (("APP", "AGGXMLIMP", "TYPE"), "cannot see")])
def test_what_oracle_notes_for_xmlagg_collect_and_xmltable_is_harmless_only_as_its_own(ref: tuple, why: str) -> None:
    got = builtins.Unread(read={"APP"}, maintained={"SYS"}).why(*ref)
    assert why in got if why else not got, got


def test_a_public_synonym_named_like_the_schema_hides_it() -> None:
    cat = _cat(units={"f": "FUNCTION f RETURN NUMBER IS BEGIN RETURN app.g; END;", "g": "FUNCTION g RETURN NUMBER IS BEGIN RETURN 1; END;"})
    assert not builtins.unit_reasons(cat)["f"]
    cat.supplied = builtins.Supplied(over={"app"})
    assert "which Oracle takes first" in builtins.unit_reasons(cat)["f"][0]


def test_the_tools_own_statements_name_oracles_packages_with_their_owner() -> None:
    text = open(__import__("inspect").getsourcefile(OracleEngine), encoding="utf-8").read()
    assert not re.findall(r"(?:BEGIN|:=|THEN|ELSE|LOOP|\")\s*(?:DBMS|UTL)_\w+\.", text)


def test_an_operator_is_asked_for_in_every_trigger_without_an_entry() -> None:
    from sqlverify.engines.oracle import OracleEngine
    eng = OracleEngine.__new__(OracleEngine)
    eng.run = lambda sql, *a, **k: Result(  # type: ignore[method-assign]
        rows=[("APP", "OP_X", "OPERATOR")] if "DISTINCT" in sql else [(1,)])
    un = builtins.Unread(read={"APP"}, whole={"APP"})
    un.texts = {("APP", "TG", "TRIGGER"): "TRIGGER tg BEFORE INSERT ON t BEGIN SELECT op_x(1) INTO v FROM dual; END;"}
    eng._bodies(un)
    assert un.refs[("APP", "TG", "TRIGGER")] == [("APP", "OP_X", "OPERATOR", "")]


@pytest.mark.parametrize("setting,text,literal", [
    ("off", "\\'; x", "E'\\\\''; x'"), ("on", "\\'; x", "'\\''; x'"), ("off", "it's", "'it''s'")])
def test_a_backslash_ends_no_literal_where_the_strings_do_not_conform(setting: str, text: str, literal: str) -> None:
    eng = PostgresEngine(None)
    eng.conn = type("C", (), {"info": type("I", (), {"parameter_status": staticmethod(lambda k: setting)})})()
    assert eng.string_literal(text) == literal


@pytest.mark.parametrize("text,calls", [
    ("select id from t order by hash(id)", ["hash"]), ("select sum(a) over (partition by list(b)) from t", ["list"]),
    ("create table x (a int) partition by hash (a)", ["hash"]), ("select max(index) from t join u on ring(u.id)", ["ring"]),
    ("create unique index i on ring (a)", ["ring"]), ("select app.t.pay from app.t", ["pay"]), ("select app.pay from app.t app", ["pay"]),
    ("select g.ring from generate_series(1, 2) g", ["ring"]), ("select g.ring from t g", []), ("select t.pay, t.ring from t", ["pay"]),
    ("select into type ring(1)", ["ring"]), ("select 1 from t a join t b on ring(a.id)", ["ring"]), ("select d.ring from current_date d", ["ring"]),
    ("select sum(generate_series.ring) from generate_series(1, 2)", ["ring"]), ("select (o).i.pay from q", ["pay"]),
    ("select o.i.pay from q o", ["pay"]), ("select x.ring from (select 1 as ring) x", []),
    ("select x.ring from (values (1, 2)) as x(id, ring)", []), ("select x.ring from rows from (g(1)) x", ["ring"]),
    ("select x.ring from (t a join u b on true) x, lateral g(1) y", []), ("select y.ring from t x, lateral g(1) as y", ["ring"]),
    ("select x.pay from (select 1 as pay) x", ["pay"]), ("select ring, t.ring from t", []), ("select ring.id from t ring", []),
    ("declare x text := $\U0001F600$it's$\U0001F600$; begin perform ring(1); x := 'a'; end", ["ring"])])
def test_a_function_is_seen_where_a_word_of_the_grammar_or_a_column_may_stand(text: str, calls: list) -> None:
    cat = Catalog(schemas=["app"])
    cat.functions = [Function("app", n, [Param("p", t, "IN", t.replace("integer", "pg_catalog.int4"))], "integer", "x") for n, t in (
        ("hash", "integer"), ("list", "integer"), ("ring", "integer"), ("pay", "app.t"))]
    assert sources.Units(cat, "postgres").calls(text) == calls


def test_truncate_without_a_blank_is_ddl() -> None:
    from sqlverify import writes
    said = [bool(writes.forbidden("begin %s; end" % t, "postgres")) for t in (
        'truncate"app"."t"cascade', "truncate table t", 'truncate table"t"', "truncate t", "truncated := 1", "x := truncate(1)")]
    assert said == [True] * 4 + [False] * 2


# ---------------------------------------------------------------- 0.4.2, Oracle: a table's LOB, names with a dollar

_TEMP = "dbms_lob.createtemporary(c, TRUE); dbms_lob.writeappend(c, 1, 'x'); "
_GET = "SELECT body INTO c FROM docs WHERE id = 1 FOR UPDATE; "


def _lob_cat(**more: object) -> Catalog:
    from sqlverify.engines.base import Column, Table, View
    cat = Catalog(schemas=["app"])
    for n, cols in (("docs", (("id", "NUMBER(9)"), ("status", "VARCHAR2(9)"), ("body", "CLOB"))), ("logs", (("n", "NUMBER"),)),
                    ("lists", (("id", "NUMBER"), ("items", "APP.NUMS"))), ("refs", (("id", "NUMBER"), ("r", "REF APP.DOC_T")))):
        cat.tables[("app", n)] = Table("app", n, [Column(*c) for c in cols])
    cat.views = {("app", n): View("app", n, t) for n, t in (("v_all", "SELECT * FROM docs"), ("v_plain", "SELECT id, status FROM docs"),
                                                          ("v_far", "SELECT x.id FROM v_all x"))}
    cat.synonyms = {"d2": ("app", "DOCS")}
    cat.unread = builtins.Unread(read={"APP"}, maintained={"SYS"}, refs={("APP", "F", "FUNCTION"): [
        ("APP", "DOC_OBJ", "TABLE", ""), ("OTHER", "FAR_DOCS", "TABLE", ""), ("SYS", "DUAL", "TABLE", ""), ("APP", "LOGS", "TABLE", "")]})
    for k, v in more.items():
        setattr(cat, k, v)
    return cat


@pytest.mark.parametrize("decl,stmt,told", [
    ("c CLOB;", _GET + "dbms_lob.writeappend(c, 1, 'x');", True), ("c CLOB;", _GET + "j.to_clob(c);", True),
    ("c CLOB;", _GET + "j.get_clob('a', c);", True), ("c CLOB;", _GET + 'lb."APPEND"(c, p);', True), ("c CLOB;", _GET + "dbms_lob.close(c);", True),
    ("c CLOB;", "SELECT body INTO c FROM docs; DELETE FROM logs; dbms_lob.trim(c, 0);", True),
    ("c CLOB;", "UPDATE docs SET status = 'x' WHERE id = 1 RETURNING body INTO c; dbms_lob.trim(c, 0);", True),
    ("c CLOB;", "UPDATE docs SET status = f(1, body) WHERE id = 1; dbms_lob.trim(c, 0);", True),
    ("r docs%ROWTYPE;", "SELECT * INTO r FROM docs FOR UPDATE; dbms_lob.trim(r.body, 0);", True),
    ("r docs%ROWTYPE;", "SELECT d.* INTO r FROM d2 d FOR UPDATE; dbms_lob.trim(r.body, 0);", True),
    ("c CLOB;", "SELECT body INTO c FROM v_far FOR UPDATE; dbms_lob.trim(c, 0);", True),  # it names one that holds a LOB
    ("c CLOB;", "SELECT z INTO c FROM v_all FOR UPDATE; dbms_lob.trim(c, 0);", True),
    ("c CLOB;", "SELECT z INTO c FROM doc_obj FOR UPDATE; dbms_lob.trim(c, 0);", True),
    ("c CLOB;", "SELECT z INTO c FROM far_docs FOR UPDATE; dbms_lob.trim(c, 0);", True),
    ("m doc_t;", "SELECT deref(r) INTO m FROM refs FOR UPDATE; dbms_lob.trim(m.body, 0);", True),
    ("m nums;", "SELECT items INTO m FROM lists FOR UPDATE; m.extend;", True),
    ("c CLOB;", _TEMP + "INSERT INTO docs (id, body) VALUES (1, c);", False), ("c CLOB;", _TEMP + "UPDATE docs SET status = 'x', body = c;", False),
    ("c CLOB;", _TEMP + "MERGE INTO docs d USING dual ON (d.id = 1) WHEN MATCHED THEN UPDATE SET d.body = c;", False),
    ("c CLOB;", _TEMP + "UPDATE docs SET (status, body) = (SELECT 'a', c FROM dual) WHERE id = 1;", False),
    ("c CLOB;", _TEMP + "SELECT COUNT(*) INTO n FROM docs; INSERT INTO logs VALUES (n);", False),
    ("c CLOB;", _TEMP + "SELECT id INTO n FROM v_plain; INSERT INTO logs VALUES (n); SELECT 1 INTO n FROM dual;", False),
    ("c CLOB;", _GET + "INSERT INTO logs VALUES (dbms_lob.getlength(c)); c := j.to_clob(); c := j.get_clob('a');", False),
    ("c CLOB;", "SELECT body INTO c FROM docs; dbms_lob.trim(c, 0);", False), ("c CLOB; body CLOB;", _TEMP + "fill(body); DELETE FROM logs;", False)])
def test_a_routine_that_may_write_into_a_tables_lob_is_left_out(decl: str, stmt: str, told: bool) -> None:
    from sqlverify.lobs import Lobs
    text = "FUNCTION g(p CLOB) RETURN NUMBER IS %s BEGIN %s RETURN 1; END;" % (decl, stmt)
    assert bool(Lobs(_lob_cat()).told([("its own text", text)])) is told
    a, b = stmt[:stmt.index(";") + 1], stmt[stmt.index(";") + 1:]  # the same in two routines
    assert bool(Lobs(_lob_cat()).told([("its own text", "BEGIN %s h; END;" % a), ("unit H", "PROCEDURE h IS BEGIN %s END;" % b)])) is told


def test_a_lob_in_a_trigger_in_a_package_variable_and_through_a_virtual_column() -> None:
    from types import SimpleNamespace
    from sqlverify.engines.base import Package
    from sqlverify.lobs import Lobs
    lobs = Lobs(_lob_cat())
    trig = "TRIGGER t BEFORE UPDATE ON docs FOR EACH ROW BEGIN %s END;"
    assert lobs.told([("trigger APP.T on app.docs", trig % "dbms_lob.trim(:NEW.body, 0);")])
    assert not lobs.told([("trigger APP.T on app.docs", trig % "dbms_lob.trim(c, 0); :NEW.status := 'x';")])
    for typ, told in (("CLOB", True), ("docs.body%TYPE", True), ("docs%ROWTYPE", True), ("t_list", True), ("VARCHAR2(9)", False), ("docs.id%TYPE", False)):
        pkg = Package("APP", "K", "PACKAGE k IS v %s; END;" % typ, "PACKAGE BODY k IS END;")
        with_k = Lobs(_lob_cat(), {("app", "k"): SimpleNamespace(pkg=pkg, variables={"v"})})
        assert bool(with_k.told([("its own text", "BEGIN DELETE FROM logs; dbms_lob.trim(k.v, 0); END;")])) is told, typ
    cat = _lob_cat()
    cat.unread.refs[("APP", "DOCS", "TABLE")] = [("APP", "PU", "FUNCTION", "")]
    text = "BEGIN INSERT INTO logs SELECT %s FROM docs; END;"
    assert Lobs(cat).told([("its own text", text % "body")]) and not Lobs(cat).told([("its own text", text % "id")])


def test_the_writers_of_a_lob_are_those_the_catalog_names_and_those_known_by_name() -> None:
    from sqlverify.lobs import Lobs
    text = "BEGIN " + _GET + "dbms_new.fill(c); END;"
    assert not Lobs(_lob_cat()).told([("its own text", text)])
    for sup in (builtins.Supplied(lob_out={"fill"}), builtins.Supplied(lob_unseen={"dbms_new"})):
        assert Lobs(_lob_cat(supplied=sup)).told([("its own text", text)])
    calm = _GET + "dbms_lob.createtemporary(c, TRUE); dbms_lob.freetemporary(c);"
    assert not Lobs(_lob_cat(supplied=builtins.Supplied(lob_out={"createtemporary"}))).told([("its own text", calm)])


def test_a_json_text_put_into_a_tables_lob_is_a_change() -> None:
    stmt = "SELECT x INTO c FROM t WHERE id = 1 FOR UPDATE; j.%s; RETURN 1;"
    decl = "c CLOB; j json_object_t := json_object_t('{}');"
    for call, told in (("to_clob(c)", True), ("get_clob('a', c)", True), ("put('a', 1)", False)):
        assert ("can be a table's" in _left(_cat(_solo(stmt % call, decl)))["solo.g"]) is told, call


def test_a_name_with_a_dollar_that_begins_like_a_word_is_a_name() -> None:
    from sqlverify import writes
    many = "INSERT ALL INTO a (x$select) VALUES (1) INTO b (y) VALUES (2) SELECT 1 FROM dual;"
    assert writes.written(many, "oracle") == ["a", "b"] and writes.written_events(many, "oracle") == [("a", "INSERT"), ("b", "INSERT")]
    assert writes.written("INSERT ALL INTO a VALUES (1) SELECT x FROM c; INSERT INTO d SELECT 1 FROM e;", "oracle") == ["d", "a"]
    assert writes.unplaced_writes("UPDATE or$t PARTITION (p) SET a = 1;", "oracle")
    for text, told in (("select$x", True), ("with$x", True), ("SELECT 1 FROM dual", False), ("(WITH q AS (SELECT 1 FROM dual) SELECT 1 FROM q)", False)):
        assert ("dynamic SQL" in sources.direct_reasons("BEGIN OPEN c FOR %s; END;" % text, "oracle")) is told, text


@pytest.mark.parametrize("text,config,told", [
    ("select 1", ['search_path="$user", app'], "$user"), ("set local search_path = \"$user\"; select 1", [], "$user"),
    ("select 1", ["search_path=app"], ""), ("select '$user'", [], "")])
def test_the_user_in_a_search_path_is_not_followed_where_a_schema_has_a_roles_name(text: str, config: list, told: str) -> None:
    fn = Function("app", "f", [], "integer", text, config=config)
    assert told in sources.path_unknown(fn, ["app"], {"postgres"}) and bool(sources.path_unknown(fn, ["app"], {"postgres"})) is bool(told)
    assert sources.path_unknown(fn, ["app"]) == ""  # no such schema: the server passes the name over


def test_set_schema_sets_the_path_and_a_setting_must_be_one_plain_text() -> None:
    assert all(sources.sets_path(t) for t in ("set local schema 'act'", "SET SCHEMA 'x'", "set session schema 'x'", "set search_path = x"))
    assert not any(sources.sets_path(t) for t in ("update t set schema_name = 1", "alter table t rename to s", "set local work_mem = 1"))
    cat = Catalog(schemas=["app"])
    cat.outside_routines, cat.steady_routines = {"set_config": [("pg_catalog", "")]}, set()
    res = pg_builtins.Resolver(cat, target=True)
    for arg in ("'search' || '_path'", "x", "e'search\\x5fpath'", "setting_name => 'x'"):
        assert "one plain text" in " ".join(res.reasons("select set_config(%s, 'act', true)" % arg)), arg
    for arg in ("'work_mem'", "'work_mem'::text"):
        assert "one plain text" not in " ".join(res.reasons("select set_config(%s, '4MB', true)" % arg)), arg


def test_a_schema_is_named_by_its_exact_letters_where_two_differ_by_case_only() -> None:
    cat = Catalog(schemas=["app"])
    cat.outside_routines, cat.schemas_by_case = {}, {"app"}
    res = pg_builtins.Resolver(cat, target=True)
    assert "the schema APP" in " ".join(res.reasons('select a from "APP".t'))
    assert res.reasons('select a from app.t, APP.u, "app".v') == []
    cat.schemas = ["app", "APP"]
    assert "the schema app" in " ".join(pg_builtins.Resolver(cat, target=True).reasons("select a from app.t"))


@pytest.mark.parametrize("body,when,told", [("insert into app.log values (1)", "write", True), ("return 1", "write", False),
                                            ("delete from app.log", "read", True), ("return 1", "read", False)])
def test_a_place_that_writes_leaves_out_what_reaches_it(body: str, when: str, told: bool) -> None:
    from sqlverify.engines.base import Hidden
    cat = Catalog(schemas=["app"])
    cat.functions, cat.outside_routines = [Function("app", "put", [], "integer", "begin %s; end" % body, language="plpgsql")], {}
    cat.hidden = [Hidden("the default of", "select (app.put()); ", tables={("app", "t")}, names={"t"} if when == "read" else set(), when=when)]
    res = pg_builtins.Resolver(cat, target=True)
    assert bool(res.on_write(("app", "t"))) is told and bool(res.reasons("select 1 from app.t")) is (told and when == "read")


@pytest.mark.parametrize("name,types,told", [
    ("ORD_TOTAL", {}, True), ("UTL_RAW", {}, True), ("XDB", {}, True), ("OPX", {"INDEX": "VALID"}, True), ("OPX", {"FUNCTION": "VALID"}, False)])
def test_an_operator_is_not_known_by_its_name(name: str, types: dict, told: bool) -> None:
    un = builtins.Unread(read={"APP"}, maintained={"SYS", "XDB"}, whole={"APP"})
    un.texts = {("APP", "TG", "TRIGGER"): "TRIGGER tg BEFORE INSERT ON t BEGIN SELECT %s(1) INTO v FROM dual; END;" % name}
    un.objects = {("APP", name): types} if types else {}
    assert bool(un._may_be_operators("APP", "TG")) is told
    un.texts[("APP", "TG", "TRIGGER")] = "TRIGGER tg BEFORE INSERT ON t BEGIN SELECT utl_raw.length(x) INTO v FROM dual; END;"
    assert un._may_be_operators("APP", "TG") == []


def test_a_table_filled_and_the_columns_of_on_conflict_are_no_calls() -> None:
    from sqlverify.sources import named_calls
    for text, calls in (("insert into app.customer(id, a) values (k) on conflict (id) do update set a = 1", []),
                        ('insert into "customer" (a) select app.customer(2)', ["customer"]), ("insert into x (conflict(1))", ["conflict"]),
                        ("select 1 from t join u on conflict(a, b) where x", ["conflict"]), ("merge into customer (3)", ["customer"])):
        assert [n for n, _, _ in named_calls(text, lambda n: n in ("conflict", "customer"), lambda n, row: True)] == calls, text

@pytest.mark.parametrize("text,told", [
    ("PERFORM set_config('extra_float_digits', '-15', true)", True), ("SET LOCAL extra_float_digits = -15", True),
    ("SET EXTRA_FLOAT_DIGITS TO 0", True), ("PERFORM set_config(k, '-15', true)", True), ("PERFORM set_config('extra_' || k, '1', true)", True),
    ("PERFORM pg_catalog.\"set_config\"(setting_name => 'a.b', new_value => '1', is_local => true)", True),
    ("PERFORM set_config('app.who', '1', true)", False), ("PERFORM set_config('app.who'::text, k, true)", False), ("NULL", False)])
def test_a_text_that_may_change_how_numbers_are_printed_is_left_out(text: str, told: bool) -> None:
    fn = Function("app", "f", [], "integer", "BEGIN %s; RETURN 1; END" % text, "plpgsql", True, False, "", "function")
    fn.config = ["extra_float_digits=0"]  # in the header it ends with the call
    cat = Catalog(schemas=["app"])
    cat.functions = [fn]
    for target in (False, True):
        assert ("extra_float_digits" in " ".join(pg_builtins.unit_reasons(cat, target=target)["f"])) is told


# ---------------------------------------------------------------- 0.4.2: what a search_path can lead to, and the code of an extension

@pytest.mark.parametrize("text,said", [
    ("SET LOCAL search_path = app, \"Ox\"; x", {"app", "ox"}), ("set/**/search_path/* */to ox;", {"ox"}),
    ("PERFORM set_config('search_path', 'a, ox', true)", {"a", "ox"}), ("SELECT set_config ( 'SEARCH_PATH' , 'ox', false)", {"ox"}),
    ("UPDATE t SET schema = 1; x := 'please reset it'", set()), ("SELECT 1", set()),
    ("SET search_path TO DEFAULT", None), ("RESET search_path", None), ("RESET ALL", None), ("DISCARD ALL", None),
    ("SET search_path = 'ox'", None), ("SET SCHEMA 'ox'", None), ("SET SCHEMA $$ox$$", None), ('SET "search_path" = ox', None),
    ("PERFORM set_config('search_path', p, true)", None), ("PERFORM set_config('search_path', NULL, true)", None),
    ("EXECUTE 'SET search_path = ' || p || ';'", None), ("EXECUTE concat('set search_path = ', p, ';')", None),
    ("EXECUTE concat($a$ set_config('search_path','$a$, p, $b$', true)$b$)", None),
    ("UPDATE pg_settings SET setting = 'ox' WHERE name = 'search_path'", None)])
def test_the_schemas_of_a_path_that_a_text_sets(text, said) -> None:
    from sqlverify.sources import paths_set
    assert paths_set(text) == said


def _xcat(texts: dict, path: set | None, code: dict, **places: str) -> Catalog:
    """An operator + of an extension in the schema ox, whose function is ox.plus."""
    from sqlverify.engines.base import Hidden
    from sqlverify.sources import WRITTEN
    cat = _tcat(texts, plus=[("ox", "orafce" + WRITTEN)], other=[("ox", "orafce" + WRITTEN)])
    cat.path_schemas, cat.extension_code = path, {("ox", n): t for n, t in code.items()}
    cat.hidden = [Hidden("the operator ox.+", "select ox.plus();", symbol="+", schema="" if path is None or "ox" in path else "ox")]
    return cat


ACTS, ADDS = "SELECT $1 || util.log_it($1)", "SELECT $1 + interval '1 day' * $2"


@pytest.mark.parametrize("path,code,text,called", [
    ({"app", "public"}, ACTS, "select p + 1", True), ({"app", "ox"}, ACTS, "select p + 1", False), (None, ACTS, "select p + 1", False),
    ({"app"}, ACTS, "select p operator(ox.+) 1", False), ({"app"}, ACTS, "select p OPERATOR ( \"ox\" /* c */ . + ) 1", False),
    ({"app"}, ACTS, "select p operator(OX.+) 1", False), ({"app"}, ACTS, "select p - 1", True),
    ({"app", "ox"}, ADDS, "select p + 1", True), (None, ADDS, "select p + 1", True), ({"app"}, ADDS, "select ox.plus(p, 1)", True),
    ({"app"}, ACTS, "select ox.plus(p, 1)", False), ({"app", "ox"}, "SELECT ox.other($1)", "select p + 1", False),
    ({"app", "ox"}, "SELECT app.moves($1)", "select p + 1", False), ({"app", "ox"}, "SELECT nextval('app.s')", "select p + 1", False),
    ({"app", "ox"}, "BEGIN EXECUTE $1; END", "select p + 1", False), ({"app", "ox"}, "DELETE FROM app.t", "select p + 1", False)])
def test_an_operator_of_an_extension_counts_where_a_path_leads_to_it_and_its_code_acts(path, code, text, called) -> None:
    from sqlverify.pg_builtins import unit_reasons
    cat = _xcat({"f": text, "moves": "select nextval('app.s')"}, path, {"plus": code})
    got = unit_reasons(cat, target=True)["f"]
    assert (got == []) is called, got
    if "ox.plus(" in text:  # a source is asked for more: there the code of an extension is not taken from its text
        assert unit_reasons(cat)["f"]


def test_the_code_of_an_extension_that_calls_other_code_of_it_is_followed() -> None:
    from sqlverify.pg_builtins import harmless_code, unit_reasons
    for deep, good in ((ADDS, {("ox", "plus"), ("ox", "other")}), (ACTS, set())):
        cat = _xcat({"f": "select 1"}, {"app", "ox"}, {"plus": "SELECT ox.other($1, $2)", "other": deep})
        assert harmless_code(cat) == good
    cat = _xcat({"f": "select 1"}, {"app", "ox"}, {"plus": "SELECT ox.other($1, $2)"})  # other: of another language
    assert harmless_code(cat) == set()
    cat = _xcat({"f": "select ox.other(1)", "g": "select p + 1"}, {"app", "ox"}, {"plus": "SELECT ox.other($1, $2)", "other": ADDS})
    cat.extension_volatile = {("ox", "other")}  # VOLATILE: only other code of the extension may call it
    got = unit_reasons(cat, target=True)
    assert harmless_code(cat) == {("ox", "plus")} and got["f"] and not got["g"], got


def test_no_question_compares_a_number_of_an_object_without_its_catalog() -> None:
    """The number of an object is unique in its own catalog only: after pg_upgrade a type can have that of a function."""
    seen = 0
    for name, t in _strings_of_the_source():
        for m in re.finditer(r"(?<![\w.])(\w+|\{0\})\.(objid|refobjid|objoid)(?!\w)", t):
            i, deep = m.start(), 0  # back to the parenthesis that holds the SELECT, and on to its end
            while i > 0:
                i -= 1
                deep += t[i] == ")"
                if t[i] == "(":
                    if not deep and re.match(r"\(\s*SELECT\b", t[i:]):
                        break
                    deep = max(deep - 1, 0)
            j, deep = i + (t[i] == "("), 1
            while j < len(t) and deep:
                deep += {"(": 1, ")": -1}.get(t[j], 0)
                j += 1
            col = {"objid": "classid", "refobjid": "refclassid", "objoid": "classoid"}[m.group(2)]
            assert re.search(r"(?<![\w.])%s\.%s(?!\w)" % (re.escape(m.group(1)), col), t[i:j]), (name, t[i:j])
            seen += 1
    assert seen > 30


@pytest.mark.parametrize("path", [None, {"app", "public"}])
def test_an_overload_that_citext_brings_is_taken_from_its_text_on_either_side(path) -> None:
    """citext brings nine functions in SQL with the names of PostgreSQL's: one that somebody has rewritten is not trusted."""
    from sqlverify.pg_builtins import unit_reasons
    from sqlverify.sources import WRITTEN
    for text, good in (("SELECT pg_catalog.regexp_replace($1::pg_catalog.text, $2, $3, 'gi')", True), ("SELECT util.log_it($1)", False)):
        cat = _tcat({"f": "select replace(p, 'a', 'b')"}, replace=[("pg_catalog", ""), ("public", "citext" + WRITTEN)])
        cat.path_schemas, cat.extension_code = path, {("public", "replace"): text}
        cat.outside_routines["regexp_replace"] = [("pg_catalog", "")]
        assert [unit_reasons(cat, target=t)["f"] == [] for t in (True, False)] == [good, good]


def test_the_default_of_a_parameter_of_an_extensions_function_is_a_part_of_its_text(monkeypatch) -> None:
    """A default runs with the call that leaves the argument out, that of a compiled function too: a function that has one is
    judged by its text, to which the default belongs."""
    from sqlverify.engines.base import Result
    from sqlverify.engines.postgres import PostgresEngine
    from sqlverify.pg_builtins import unit_reasons
    from sqlverify.sources import WRITTEN
    said: list = []
    eng = PostgresEngine.__new__(PostgresEngine)
    eng.major, eng._strings = 17, "on"
    monkeypatch.setattr(eng, "run", lambda q, *a, **k: said.append(q) or Result(), raising=False)
    monkeypatch.setattr(eng, "_set_path", lambda app: None)
    eng._outside(_tcat({"f": "select 1"}), "('app')")
    assert "p.prolang NOT IN (12, 13) OR p.proargdefaults IS NOT NULL" in said[0]
    assert "'SELECT ' || pg_catalog.pg_get_expr(p.proargdefaults, 0)" in said[1] and said[1].count("p.proargdefaults IS NOT NULL") == 1
    for default, called in (("5", True), ("1, lower('A')", True), ("app.g(1)", False), ("1, util.log_it(1)", False)):
        cat = _tcat({"f": "select sinh(p)", "g": "begin perform util.log_it(1); return 1; end"}, sinh=[("pg_catalog", ""), ("ex", "x" + WRITTEN)])
        cat.path_schemas, cat.extension_code = {"app", "ex"}, {("ex", "sinh"): "BEGIN RETURN 1; END \n;\n SELECT " + default}
        assert [unit_reasons(cat, target=t)["f"] == [] for t in (True, False)] == [called, called], default


@pytest.mark.parametrize("path, code, called", [({"app"}, "SELECT util.log_it($1)", True), ({"app", "ow"}, "SELECT util.log_it($1)", False),
                                               (None, "SELECT util.log_it($1)", False), (None, "SELECT upper($1)", True)])
def test_an_overload_that_an_extension_has_of_an_own_function_counts_on_the_path_that_a_caller_sets(path, code, called) -> None:
    from sqlverify.pg_builtins import unit_reasons
    from sqlverify.sources import WRITTEN
    cat = _tcat({"h": "select 1", "f": "select h('a')"}, h=[("ow", "x" + WRITTEN)])
    cat.path_schemas, cat.extension_code = path, {("ow", "h"): code}
    assert [unit_reasons(cat, target=t)["f"] == [] for t in (True, False)] == [called, called]


@pytest.mark.parametrize("major, body", [(13, False), (14, True), (18, True)])
def test_a_path_that_something_other_than_a_routine_sets_may_lead_anywhere(monkeypatch, major, body) -> None:
    """set_config in a view, a rule, a default, a check, a policy, the WHEN of a trigger or a body without a text."""
    from contextlib import nullcontext
    from sqlverify.engines.postgres import PostgresEngine
    eng = PostgresEngine.__new__(PostgresEngine)
    eng.major = major
    monkeypatch.setattr(eng, "application_path", nullcontext)
    for found in ([], [[1]]):
        said: list = []
        got = eng._paths_set(Catalog(schemas=["app"]), lambda q: said.append(q) or (found if ":funcid 2078 " in q else []))
        assert got == (None if found else {"pg_catalog", "public", "app"})
        assert ("prosqlbody" in said[1]) is body and all(x in said[1] for x in (
            "ev_action", "ev_qual", "adbin", "conbin", "polqual", "polwithcheck", "tgqual", "typdefaultbin", "proargdefaults"))
