"""Oracle packages and name mapping, offline: reading a package's text, the reasons a routine is left out, following
calls, package state, pairing under each naming convention, overloads, the mapping file, the nearest name, the calls
built, and the report. The catalogs are built here by hand, as the Oracle and PostgreSQL adapters would return them."""
from __future__ import annotations

import json
import os
from typing import Any

import pytest

from sqlverify import cli, naming, packages, plsql, report
from sqlverify.engines.base import Catalog, Function, Package, Param, Result
from sqlverify.engines.oracle import OracleEngine
from sqlverify.functions import FnPair, run_calls
from sqlverify.match import pair

SPEC = '''PACKAGE pkg AS
  g_rate NUMBER := 0.2;
  c_max CONSTANT NUMBER := 9;
  e_bad EXCEPTION;
  TYPE r_t IS RECORD (a NUMBER);
  FUNCTION f(p_n NUMBER) RETURN NUMBER;
  FUNCTION f(p_s VARCHAR2) RETURN VARCHAR2;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER;
  FUNCTION taxed(p_n NUMBER) RETURN NUMBER;
  FUNCTION counter RETURN NUMBER;
  FUNCTION uses_other(p_n NUMBER) RETURN NUMBER;
  PROCEDURE p(p_n NUMBER);
END pkg;'''

BODY = '''PACKAGE BODY pkg AS
  g_count NUMBER := 0;
  CURSOR c_items IS SELECT CASE WHEN id > 0 THEN 1 ELSE 0 END AS x FROM items;
  FUNCTION helper(p_n NUMBER) RETURN NUMBER;
  PROCEDURE log_it(p_m VARCHAR2) IS
  BEGIN
    INSERT INTO audit_log VALUES (1, p_m); -- END; in a comment
  END log_it;
  FUNCTION f(p_n NUMBER) RETURN NUMBER IS
    v NUMBER := CASE WHEN p_n > 0 THEN 1 ELSE 0 END;
    FUNCTION nested(x NUMBER) RETURN NUMBER IS BEGIN RETURN x; END nested;
  BEGIN
    IF p_n IS NULL THEN RETURN NULL; END IF;
    FOR i IN 1 .. 2 LOOP v := v + nested(i); END LOOP;
    CASE WHEN v > 3 THEN v := 3; ELSE NULL; END CASE;
    $IF $$PLSQL_DEBUG $THEN v := 0; $END
    RETURN helper(v) + q'[ END; ]'.length;
  END f;
  FUNCTION f(p_s VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN UPPER(p_s); END f;
  FUNCTION writes(p_n NUMBER) RETURN NUMBER IS BEGIN log_it('x'); RETURN p_n; END writes;
  FUNCTION taxed(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n * (1 + g_rate); END taxed;
  FUNCTION counter RETURN NUMBER IS BEGIN g_count := g_count + 1; RETURN g_count; END counter;
  FUNCTION helper(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n; END helper;
  FUNCTION uses_other(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN other.calc(p_n); END uses_other;
  PROCEDURE p(p_n NUMBER) IS BEGIN NULL; END p;
BEGIN
  g_rate := 0.25;
END pkg;'''


def _fn(schema: str, name: str, params: list, returns: str = "NUMBER", kind: str = "function", package: str = "",
        overload: str = "", sid: int = 0) -> Function:
    fn = Function(schema, name, [Param(*p) if isinstance(p, tuple) else p for p in params], returns, "", "plsql",
                  True, False, overload, kind, package)
    fn.subprogram_id = sid  # type: ignore[attr-defined]
    return fn


def _pkg(schema: str, name: str, spec: str, body: str, routines: list) -> Package:
    pk = Package(schema, name, spec, body, "VALID", "VALID" if body else "")
    for i, r in enumerate(routines, 1):
        n, params, ret, kind_, ov = (list(r) + [None] * 5)[:5]
        pk.routines.append(_fn(schema, n, params, ret or "", kind_ or "function", name, ov or "", i))
    return pk


def _source(*pks: Package, units: dict | None = None, tables: tuple = ("items", "audit_log")) -> Catalog:
    c = Catalog(schemas=["APP"])
    for pk in pks:
        c.packages[pk.key] = pk
        if pk.body:
            c.units[pk.name.lower()] = pk.body
    c.units.update(units or {})
    for t in tables:
        c.tables[("app", t)] = None
    return c


def _main_pkg() -> Package:
    return _pkg("APP", "PKG", SPEC, BODY, [
        ("F", [("p_n", "NUMBER")], "NUMBER", "function", "1"), ("F", [("p_s", "VARCHAR2")], "VARCHAR2", "function", "2"),
        ("WRITES", [("p_n", "NUMBER")], "NUMBER"), ("TAXED", [("p_n", "NUMBER")], "NUMBER"),
        ("COUNTER", [], "NUMBER"), ("USES_OTHER", [("p_n", "NUMBER")], "NUMBER"),
        ("P", [("p_n", "NUMBER")], "", "procedure")])


def _other_pkg(body_stmt: str = "RETURN p_n * 2;") -> Package:
    return _pkg("APP", "OTHER", "PACKAGE other AS FUNCTION calc(p_n NUMBER) RETURN NUMBER; END other;",
                "PACKAGE BODY other AS FUNCTION calc(p_n NUMBER) RETURN NUMBER IS BEGIN %s END calc; END other;"
                % body_stmt, [("CALC", [("p_n", "NUMBER")], "NUMBER")])


def _pg(schema: str, name: str, types: list[str], returns: str = "numeric", kind: str = "function",
        defaults: int = 0, oid: str = "") -> Function:
    params = [Param("p%d" % i, t, "IN", "pg_catalog." + t, i >= len(types) - defaults) for i, t in enumerate(types)]
    f = Function(schema, name, params, returns, "select 1", "sql", True, False,
                 oid or "%s.%s(%s)" % (schema, name, ",".join(types)), kind)
    return f


def _target(*fns: Function, schemas: tuple = ("app",)) -> Catalog:
    c = Catalog(schemas=list(schemas))
    c.functions = list(fns)
    for f in fns:
        c.units[f.name.lower()] = c.units.get(f.name.lower(), "") + "\n" + f.source
    return c


def _port(conv: str) -> list[Function]:
    """The target functions of PKG and OTHER under a convention."""
    def nm(p: str, r: str) -> tuple[str, str]:
        sch, n = naming.convention_name(conv, p, r)
        return (sch or "app", n)
    out = []
    for p, r, types, ret in (("pkg", "f", ["numeric"], "numeric"), ("pkg", "f", ["varchar"], "character varying"),
                             ("pkg", "writes", ["numeric"], "numeric"), ("pkg", "taxed", ["numeric"], "numeric"),
                             ("pkg", "counter", [], "numeric"), ("pkg", "uses_other", ["numeric"], "numeric"),
                             ("pkg", "p", ["numeric"], "void"), ("other", "calc", ["numeric"], "numeric")):
        sch, n = nm(p, r)
        out.append(_pg(sch, n, types, ret, "procedure" if r == "p" else "function"))
    return out


def _select(scat: Catalog, tcat: Catalog, conv: str = "auto", mapping: naming.Mapping | None = None,
            pkg_schemas: tuple = ("pkg", "other"), claimed: set | None = None) -> packages.Selection:
    return packages.select("oracle", "postgres", scat, tcat, ["app"], list(pkg_schemas), claimed or set(), conv,
                           mapping, set())


def _rows(sel: packages.Selection) -> dict[str, dict]:
    return {r["name"]: r for r in sel.rows}


# ---------------------------------------------------------------- reading the text


def test_tokens_skip_comments_literals_and_conditional_compilation() -> None:
    t = plsql.tokens("a -- end\n/* end */ 'end;' q'[ end; ]' \"End\" $IF $END := x.y")
    assert [(x.v, x.kind) for x in t] == [("a", "w"), ("'", "s"), ("'", "s"), ("end", "q"), ("$if", "p"),
                                         ("$end", "p"), (":=", "p"), ("x", "w"), (".", "p"), ("y", "w")]


def test_the_specification_declares_routines_and_variables() -> None:
    sp = plsql.parse_spec(SPEC)
    assert not sp.problem
    assert [(r.kind, r.name, r.params) for r in sp.routines][:3] == [("function", "f", ["p_n"]),
                                                                     ("function", "f", ["p_s"]),
                                                                     ("function", "writes", ["p_n"])]
    assert sp.routines[-1].kind == "procedure"
    assert sp.variables == ["g_rate"]  # not the constant, the exception or the type
    assert sp.routines[0].text.strip() == "FUNCTION f(p_n NUMBER) RETURN NUMBER;"


def test_the_body_is_split_into_its_routines_with_the_initialisation_apart() -> None:
    b = plsql.parse_body(BODY)
    assert not b.problem, b.problem
    assert [r.name for r in b.routines] == ["log_it", "f", "f", "writes", "taxed", "counter", "helper",
                                           "uses_other", "p"]
    assert [r.name for r in b.forwards] == ["helper"]
    f1 = b.routines[1]
    assert f1.text.startswith("FUNCTION f(p_n NUMBER)") and f1.text.endswith("END f;")
    assert "nested" in f1.text and "q'[ END; ]'" in f1.text
    assert b.variables == ["g_count"] and b.has_init_block and "g_rate := 0.25" in b.init_text
    assert "c_items" in b.init_text  # a cursor declaration is part of what runs on first use


def test_a_text_that_is_not_closed_is_reported_not_guessed() -> None:
    b = plsql.parse_body("PACKAGE BODY x AS FUNCTION f RETURN NUMBER IS BEGIN RETURN 1;")
    assert b.problem
    assert plsql.wrapped("PACKAGE BODY x wrapped \na000000\n")


def test_calls_and_assignments_are_read_with_their_qualifiers() -> None:
    calls = plsql.calls_in("x := other.calc(1) + app.pkg.f(2) + helper(3);")
    assert ("other", "calc") in calls and ("app", "pkg", "f") in calls and ("helper",) in calls
    assert ("calc",) not in calls
    assert plsql.assigned("g_n := 1; pkg.v := 2; x.y.z(3);") == {"g_n", "pkg.v"}


# ---------------------------------------------------------------- reasons

def test_every_public_routine_is_accounted_for_and_private_ones_are_listed() -> None:
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port("dollar")))
    rows = _rows(sel)
    assert set(rows) == {"pkg.f(number)", "pkg.f(varchar2)", "pkg.writes", "pkg.taxed", "pkg.counter",
                         "pkg.uses_other", "pkg.p", "other.calc", "pkg.log_it", "pkg.helper"}
    assert rows["pkg.log_it"]["left_out"] == packages.REASON_PRIVATE and rows["pkg.log_it"]["kind"] == "procedure"
    assert rows["pkg.helper"]["left_out"] == packages.REASON_PRIVATE
    assert rows["pkg.p"]["left_out"] == packages.REASON_PROCEDURE and rows["pkg.p"]["target"] == "app.pkg$p"
    compared = {fp.name for fp in sel.eligible}
    assert compared == {"pkg.f(number)", "pkg.f(varchar2)", "pkg.taxed", "pkg.counter", "pkg.uses_other",
                        "other.calc"}
    left = {x["name"]: x["reason"] for x in sel.left_out}
    assert left["pkg.writes"].startswith("changes data: source: calls PKG.LOG_IT (INSERT)")


def test_calls_into_other_packages_and_their_initialisation_are_followed() -> None:
    sel = _select(_source(_main_pkg(), _other_pkg("UPDATE items SET id = id; RETURN 1;")), _target(*_port("dollar")))
    left = {x["name"]: x["reason"] for x in sel.left_out}
    assert left["pkg.uses_other"].startswith("changes data: source: calls OTHER.CALC (UPDATE)")
    # an initialisation block that writes makes every routine of the package write
    other = _other_pkg()
    other.body = other.body.replace("END other;", "BEGIN INSERT INTO audit_log VALUES (1, 'x'); END other;")
    sel = _select(_source(_main_pkg(), other), _target(*_port("dollar")))
    left = {x["name"]: x["reason"] for x in sel.left_out}
    assert "the initialisation of package OTHER (INSERT)" in left["other.calc"]
    assert "the initialisation of package OTHER (INSERT)" in left["pkg.uses_other"]


@pytest.mark.parametrize("stmt,start", [
    ("PRAGMA AUTONOMOUS_TRANSACTION; BEGIN RETURN 1;", "changes data: source: an autonomous transaction"),
    ("BEGIN EXECUTE IMMEDIATE 'select 1 from dual'; RETURN 1;", "dynamic SQL"),
    ("v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM user_tables; RETURN v;", "not comparable: reads the engine's own"),
    ("BEGIN DBMS_SCHEDULER.RUN_JOB('J'); RETURN 1;", "changes data: source: calls DBMS_SCHEDULER"),
    ("BEGIN RETURN otherapp.calc(1);", "whether it changes data is unknown: source: calls OTHERAPP.CALC in the "
                                        "schema OTHERAPP"),
    ("BEGIN RETURN syn_calc(1);", "whether it changes data is unknown: source: calls SYN_CALC through the synonym"),
])
def test_reasons_read_from_the_routine_and_what_it_reaches(stmt: str, start: str) -> None:
    body = "PACKAGE BODY solo AS FUNCTION g(p_n NUMBER) RETURN NUMBER IS %s END g; END solo;" % stmt
    pk = _pkg("APP", "SOLO", "PACKAGE solo AS FUNCTION g(p_n NUMBER) RETURN NUMBER; END solo;", body,
              [("G", [("p_n", "NUMBER")], "NUMBER")])
    scat = _source(pk)
    scat.synonyms["syn_calc"] = ("FARAWAY", "CALC")
    sel = packages.select("oracle", "postgres", scat, _target(_pg("app", "solo$g", ["numeric"])), ["app"], [],
                          set(), "auto", None, {"OTHERAPP", "APP"})
    assert sel.left_out and sel.left_out[0]["reason"].startswith(start), sel.left_out


@pytest.mark.parametrize("params,returns,start", [
    ([("p", "BOOLEAN")], "NUMBER", "a PL/SQL-only type on this server: BOOLEAN (parameter p)"),
    ([], "BOOLEAN", "a PL/SQL-only type on this server: BOOLEAN (the result)"),
    ([("p", "PL/SQL RECORD (PKG.R_T)")], "NUMBER", "a PL/SQL-only type: a record"),
    ([("p", "TABLE (PKG.T_T)")], "NUMBER", "a PL/SQL-only type: a collection"),
    ([], "REF CURSOR", "a PL/SQL-only type: a cursor"),
    ([("p", "NUMBER", "OUT")], "NUMBER", "an OUT or IN OUT parameter (p)"),
    ([("p", "NUMBER", "IN/OUT")], "NUMBER", "an OUT or IN OUT parameter (p)"),
    ([("p", "INTERVAL DAY TO SECOND")], "NUMBER", "a type the comparison does not pass as one value"),
])
def test_routines_sql_cannot_call_with_one_value_are_left_out(params: list, returns: str, start: str) -> None:
    fn = _fn("APP", "G", params, returns, package="PKG")
    assert packages.property_reason(fn, False).startswith(start)
    assert packages.property_reason(_fn("APP", "G", [], "NUMBER", package="PKG"), True).startswith("a pipelined")


def test_a_package_that_does_not_compile_or_has_no_body_is_left_out() -> None:
    pk = _main_pkg()
    pk.body_status = "INVALID"
    rows = _rows(_select(_source(pk, _other_pkg()), _target(*_port("dollar"))))
    assert rows["pkg.taxed"]["left_out"].startswith("not valid on the source (the package body")
    pk.body_status, pk.body = "", ""
    rows = _rows(_select(_source(pk, _other_pkg()), _target(*_port("dollar"))))
    assert rows["pkg.taxed"]["left_out"] == "the package has no body on the source"


def test_package_state_is_reported_and_reset_before_each_source_call() -> None:
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port("dollar")))
    fps = {fp.name: fp for fp in sel.eligible}
    assert fps["pkg.taxed"].state == ["reads PKG.G_RATE"] and fps["pkg.taxed"].reset_source_state
    assert fps["pkg.counter"].state == ["sets PKG.G_COUNT"]
    assert not fps["other.calc"].state and not fps["other.calc"].reset_source_state
    assert any(n.startswith("depends on package state") for n in fps["pkg.taxed"].notes)


def test_the_text_given_for_a_routine_is_its_own_and_its_declaration() -> None:
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port("dollar")))
    src = {fp.name: fp for fp in sel.eligible}["pkg.taxed"].src.source
    assert "FUNCTION taxed(p_n NUMBER) RETURN NUMBER;" in src  # the specification's line
    assert "RETURN p_n * (1 + g_rate); END taxed;" in src
    assert "counter" not in src.lower() and "log_it" not in src


# ---------------------------------------------------------------- pairing

@pytest.mark.parametrize("conv,target", [("schema", "pkg.taxed"), ("dollar", "app.pkg$taxed"),
                                         ("underscore", "app.pkg_taxed"), ("double-underscore", "app.pkg__taxed")])
def test_each_convention_is_detected_from_the_target(conv: str, target: str) -> None:
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port(conv), schemas=("app", "pkg", "other")))
    assert sel.packages["PKG"]["convention"] == conv
    assert "detected from the target" in sel.packages["PKG"]["how"]
    assert _rows(sel)["pkg.taxed"]["target"] == target


def test_a_convention_can_be_forced_and_then_no_other_is_used() -> None:
    tc = _target(*_port("dollar"))
    sel = _select(_source(_main_pkg(), _other_pkg()), tc, conv="underscore")
    assert _rows(sel)["pkg.taxed"]["left_out"] == packages.REASON_NO_COUNTERPART
    assert "given with --package-naming" in sel.packages["PKG"]["how"]


def test_two_conventions_finding_as_many_leave_the_package_out() -> None:
    tc = _target(*(_port("dollar") + _port("underscore")))
    rows = _rows(_select(_source(_main_pkg(), _other_pkg()), tc))
    assert rows["pkg.taxed"]["left_out"].startswith("counterparts found under more than one naming convention")
    assert rows["pkg.taxed"]["target"] is None


def test_overloads_are_paired_by_count_then_kinds_and_never_by_guess() -> None:
    S = [_fn("APP", "F", [("a", "NUMBER")], package="P", overload="1"),
         _fn("APP", "F", [("a", "VARCHAR2")], "VARCHAR2", package="P", overload="2"),
         _fn("APP", "F", [("a", "NUMBER"), ("b", "DATE")], package="P", overload="3")]
    T = [_pg("app", "p$f", ["character varying"], oid="1"), _pg("app", "p$f", ["numeric"], oid="2"),
         _pg("app", "p$f", ["numeric", "timestamp without time zone"], oid="3")]
    got = {s.overload: (t.overload if t else None, why) for s, t, why in packages._pair_overloads(S, T, "postgres")}
    assert got == {"1": ("2", ""), "2": ("1", ""), "3": ("3", "")}
    # two source overloads of the same kinds (NUMBER and BINARY_DOUBLE are both numbers): neither is paired
    S2 = [_fn("APP", "G", [("a", "NUMBER")], package="P", overload="1"),
          _fn("APP", "G", [("a", "BINARY_DOUBLE")], package="P", overload="2")]
    T2 = [_pg("app", "p$g", ["numeric"], oid="1"), _pg("app", "p$g", ["double precision"], oid="2")]
    assert all(t is None and why.startswith(packages.REASON_DOUBT)
               for _, t, why in packages._pair_overloads(S2, T2, "postgres"))
    # one routine on each side with that number of parameters: paired, as standalone functions are
    S3 = [_fn("APP", "H", [("a", "NUMBER")], package="P")]
    assert packages._pair_overloads(S3, [_pg("app", "p$h", ["text"])], "postgres")[0][1] is not None


def test_an_overload_reachable_through_defaults_is_not_called() -> None:
    S = [_fn("APP", "A", [("n", "NUMBER")], package="P", overload="1"),
         _fn("APP", "A", [("n", "NUMBER"), Param("m", "NUMBER", "IN", "", True)], package="P", overload="2")]
    T = [_pg("app", "p$a", ["numeric"], oid="1"), _pg("app", "p$a", ["numeric", "numeric"], oid="2", defaults=1)]
    got = {s.overload: (t, why) for s, t, why in packages._pair_overloads(S, T, "postgres")}
    assert got["1"][0] is None and "cannot be called without doubt" in got["1"][1]
    assert got["2"][0] is not None and got["2"][0].overload == "2"
    # the same doubt on the target side only
    S1 = [_fn("APP", "B", [("n", "NUMBER")], package="P")]
    T1 = [_pg("app", "p$b", ["numeric"], oid="1"), _pg("app", "p$b", ["numeric", "numeric"], oid="2", defaults=1)]
    (s, t, why), = packages._pair_overloads(S1, T1, "postgres")
    assert t is None and "(on the target)" in why


def test_a_target_function_claimed_twice_or_by_a_standalone_function_is_not_given() -> None:
    # under package_function, package A_B's routine C and package A's routine B_C both name a_b_c
    a_b = _pkg("APP", "A_B", "PACKAGE a_b AS FUNCTION c RETURN NUMBER; END a_b;",
               "PACKAGE BODY a_b AS FUNCTION c RETURN NUMBER IS BEGIN RETURN 1; END c; END a_b;",
               [("C", [], "NUMBER")])
    a = _pkg("APP", "A", "PACKAGE a AS FUNCTION b_c RETURN NUMBER; END a;",
             "PACKAGE BODY a AS FUNCTION b_c RETURN NUMBER IS BEGIN RETURN 2; END b_c; END a;",
             [("B_C", [], "NUMBER")])
    sel = _select(_source(a_b, a), _target(_pg("app", "a_b_c", [])), conv="underscore")
    rows = _rows(sel)
    assert rows["a_b.c"]["target"] is None and rows["a.b_c"]["target"] is None
    assert "would pair with more than one source routine" in rows["a_b.c"]["left_out"]
    # a target function already paired with a standalone function of the source is not a package's counterpart
    sel = _select(_source(a_b), _target(_pg("app", "a_b_c", [])), conv="underscore", claimed={("app", "a_b_c")})
    assert _rows(sel)["a_b.c"]["left_out"] == packages.REASON_NO_COUNTERPART


def test_unmatched_package_functions_get_the_nearest_target_name() -> None:
    fns = [f for f in _port("dollar") if f.name != "pkg$taxed"] + [_pg("app", "pkg$taxd", ["numeric"])]
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*fns))
    (name, forms), = sel.unmatched
    assert name == "pkg.taxed" and "pkg$taxed" in forms
    assert naming.nearest(name, ["app.pkg$taxd", "app.only_here"], forms) == "app.pkg$taxd"
    assert naming.nearest("zzz", ["app.pkg$taxd"]) == ""


# ---------------------------------------------------------------- the mapping file

def _write(tmp_path: Any, text: str) -> str:
    p = os.path.join(str(tmp_path), "map.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def test_the_mapping_file_is_read_and_checked(tmp_path: Any) -> None:
    m = naming.load(_write(tmp_path, '[schemas]\nAPP = "shop"\n[tables]\n"APP.ITEMS" = "stock_items"\n'
                                     '[package_functions]\n"PKG.TAXED" = "shop.tax_of"\n'))
    assert m.schemas == {"app": "shop"} and len(m.entries) == 3
    for bad, words in (('[tabels]\nA = "b"\n', "unknown table"), ('[tables]\nA = 1\n', "non-empty text"),
                       ('[package_functions]\nA = "b"\n', "PACKAGE.FUNCTION"), ("[tables\n", "not valid TOML"),
                       ('[views]\n"A.B.C" = "d"\n', "too many parts")):
        with pytest.raises(naming.MappingError, match=words):
            naming.load(_write(tmp_path, bad))


def test_mapping_entries_pair_as_written_and_report_what_matches_nothing(tmp_path: Any) -> None:
    m = naming.load(_write(tmp_path, '[tables]\nITEMS = "stock_items"\nNOPE = "x"\nORDERS = "y"\n'))
    ex = naming.resolve(m.section("tables"), [("app", "items"), ("app", "orders"), ("lib", "orders")],
                        [("shop", "stock_items"), ("shop", "orders")])
    assert ex == {("app", "items"): ("shop", "stock_items")}
    st = {e.source: e.status for e in m.entries}
    assert st["ITEMS"] == "applied" and st["NOPE"].startswith("source: matches nothing")
    assert "matches more than one object" in st["ORDERS"] and "target: matches nothing" in st["ORDERS"]


def test_pairing_with_a_schema_map_and_explicit_pairs_keeps_the_source_names() -> None:
    p = pair([("app", "a"), ("app", "b"), ("lib", "c")], [("shop", "a"), ("shop", "bee"), ("libx", "c")],
             ["app", "lib"], ["shop", "libx"], {"app": "shop", "lib": "libx"}, {("app", "b"): ("shop", "bee")})
    assert p.pairs == {"app.b": (("app", "b"), ("shop", "bee")), "app.a": (("app", "a"), ("shop", "a")),
                       "lib.c": (("lib", "c"), ("libx", "c"))}
    assert p.how == {"app.b": "mapping file", "app.a": "same name, schema mapped", "lib.c": "same name, schema mapped"}
    assert p.index_t[("shop", "bee")] == "app.b"
    # without a mapping: as before
    q = pair([("app", "a"), ("app", "x")], [("app", "a"), ("app", "y")], ["app"], ["app"])
    assert (q.pairs, q.source_only, q.target_only, q.how) == ({"a": (("app", "a"), ("app", "a"))}, ["x"], ["y"],
                                                              {"a": "same name"})


def test_a_package_function_pair_from_the_file_comes_before_any_convention(tmp_path: Any) -> None:
    m = naming.load(_write(tmp_path, '[package_functions]\n"PKG.TAXED" = "tax_of"\n"PKG.NOPE" = "pkg$f"\n'))
    fns = [f for f in _port("dollar") if f.name != "pkg$taxed"] + [_pg("app", "tax_of", ["numeric"])]
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*fns), mapping=m)
    r = _rows(sel)["pkg.taxed"]
    assert r["target"] == "app.tax_of" and r["paired_by"] == "mapping file"
    st = {e.source: e.status for e in m.entries}
    assert st["PKG.TAXED"] == "applied" and st["PKG.NOPE"].startswith("source: matches nothing")


# ---------------------------------------------------------------- calls

def test_the_oracle_call_names_the_package_and_types_the_nulls_of_an_overload() -> None:
    eng = OracleEngine.__new__(OracleEngine)
    fn = _fn("APP", "F", [("p_n", "NUMBER"), ("p_s", "VARCHAR2")], package="PKG", overload="2")
    assert eng.call_sql(fn, [None, None]) == \
        'SELECT "APP"."PKG"."F"(CAST(NULL AS NUMBER), CAST(NULL AS VARCHAR2(4000))) FROM dual'
    one = _fn("APP", "G", [("p_n", "NUMBER")], package="PKG")
    assert eng.call_sql(one, [None]) == 'SELECT "APP"."PKG"."G"(NULL) FROM dual'
    assert eng.call_sql(_fn("APP", "H", []), []) == 'SELECT "APP"."H" FROM dual'  # a standalone function: as before


class _Stub:
    engine = "oracle"

    def __init__(self) -> None:
        self.log: list[str] = []

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL %s" % json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.log.append(sql)
        return Result([("r", "number")], [[{"dec": "1"}]])

    def reset_package_state(self) -> None:
        self.log.append("RESET")


def test_every_source_call_of_a_function_with_package_state_starts_from_a_reset() -> None:
    src, tgt = _Stub(), _Stub()
    fp = FnPair("pkg.taxed", _fn("APP", "TAXED", [("p", "NUMBER")], package="PKG"), _pg("app", "pkg$taxed",
                                                                                         ["numeric"]))
    fp.reset_source_state = True
    run_calls(src, tgt, fp, [{"tid": "d0", "origin": "data", "values": [{"dec": "1"}]}], 5)
    assert src.log == ["RESET", "CALL [{\"dec\": \"1\"}]", "RESET", "CALL [{\"dec\": \"1\"}]"]
    assert "RESET" not in tgt.log


# ---------------------------------------------------------------- the model mode and the report

def test_the_task_file_of_a_package_function_holds_its_own_text(tmp_path: Any) -> None:
    from sqlverify import model_mode
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port("dollar")))
    fp = {f.name: f for f in sel.eligible}["pkg.taxed"]
    rec = {"calls": [], "verdict": "NO DIFFERENCE IN n CALLS"}
    task = model_mode.task_record("f0001_pkg_taxed", fp, rec, "oracle", "postgres", 1, 60, False)
    assert task["function"] == "pkg.taxed" and task["source"]["package"] == "PKG"
    assert "FUNCTION taxed(p_n NUMBER) RETURN NUMBER;" in task["source"]["source_text"]
    assert "counter" not in task["source"]["source_text"].lower()
    assert "package" not in task["target"]


def test_the_report_names_package_functions_and_counts_per_package() -> None:
    sel = _select(_source(_main_pkg(), _other_pkg()), _target(*_port("dollar")))
    from sqlverify.runner import _package_summary
    res = {"objects": [{"name": "pkg.taxed", "package": "PKG", "verdict": "DIFFERENT", "verdict_text": "DIFFERENT"}]}
    pk = _package_summary(sel, res)
    assert pk["per_package"]["PKG"]["compared"] == 1 and pk["per_package"]["PKG"]["differ"] == 1
    assert pk["per_package"]["PKG"]["private"] == 2 and pk["per_package"]["PKG"]["public procedures"] == 1
    md = "\n".join(report._packages({"packages": pk}))
    assert "| pkg.taxed | function | app.pkg$taxed |" in md and "| PKG | naming convention package$function" in md
    um = {"source_only": [{"kind": "package function", "name": "pkg.x", "nearest": "app.pkg$y"}], "target_only": []}
    assert "| source | package function | pkg.x | app.pkg$y |" in "\n".join(report._unmatched({"unmatched": um}))


def test_a_mapping_file_that_cannot_be_read_stops_the_run(tmp_path: Any, capsys: pytest.CaptureFixture) -> None:
    p = _write(tmp_path, "[nothing]\nA = 'b'\n")
    code = cli.main(["--source", "oracle://A@127.0.0.1:1/S", "--target", "postgresql://a@127.0.0.1:1/d",
                     "--mapping", p, "--out", str(tmp_path)])
    assert code == 2 and "unknown table [nothing]" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--source", "x", "--target", "y", "--out", "z", "--package-naming", "camel"])
