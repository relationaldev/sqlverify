"""The fourth fix round of the sign-off workflow, offline.

I1: the default of a parameter that the verifier always passes does not make a function variable by nature. I2: the
note of an object variable by nature names only routines whose own text holds the name, and says when a package body
was read whole. I3: a package body in which a CASE expression ends right before LOOP (or IF) is split into its
routines."""
from __future__ import annotations

import os
from types import SimpleNamespace

from sqlverify import clock, functions, packages, plsql, runner
from sqlverify.engines.base import Catalog, Function, Package, Param

README = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8").read()


# ---------------------------------------------------------------- I1: defaults of parameters always passed

def test_i1_defaults_are_removed_from_the_routine_header_only() -> None:
    text = ("FUNCTION f(p_date IN DATE := SYSDATE, p_n NUMBER DEFAULT DBMS_RANDOM.VALUE(1, 2), p_s VARCHAR2) "
            "RETURN DATE IS BEGIN RETURN p_date; END f;")
    out = plsql.without_defaults(text)
    assert "SYSDATE" not in out and "DBMS_RANDOM" not in out and "p_s VARCHAR2)" in out and "RETURN p_date" in out
    body = "FUNCTION g(p DATE := SYSDATE) RETURN DATE IS BEGIN RETURN p + (SYSDATE - SYSDATE); END g;"
    assert plsql.without_defaults(body).count("SYSDATE") == 2  # the body is kept as written
    assert plsql.without_defaults("CREATE OR REPLACE FUNCTION app.h(p IN DATE DEFAULT SYSDATE) RETURN DATE IS "
                                  "BEGIN RETURN p; END;").count("SYSDATE") == 0
    assert plsql.without_defaults("FUNCTION k RETURN DATE IS BEGIN RETURN SYSDATE; END;").count("SYSDATE") == 1


SPEC = """PACKAGE pkg_d AS
  FUNCTION age(p_born DATE, p_at DATE := SYSDATE) RETURN NUMBER;
  FUNCTION age_now(p_born DATE) RETURN NUMBER;
END pkg_d;"""
BODY = """PACKAGE BODY pkg_d AS
  FUNCTION age(p_born DATE, p_at DATE := SYSDATE) RETURN NUMBER IS
  BEGIN
    RETURN TRUNC(MONTHS_BETWEEN(p_at, p_born) / 12);
  END age;
  FUNCTION age_now(p_born DATE) RETURN NUMBER IS
  BEGIN
    RETURN age(p_born);
  END age_now;
END pkg_d;"""


def _catalog() -> Catalog:
    pk = Package("APP", "PKG_D", SPEC, BODY, "VALID", "VALID")
    for i, (n, k) in enumerate((("AGE", 2), ("AGE_NOW", 1)), 1):
        fn = Function("APP", n, [Param("p%d" % j, "DATE", "IN", "", j == 1) for j in range(k)], "NUMBER", "",
                      "plsql", True, False, "", "function", "PKG_D")
        fn.subprogram_id = i  # type: ignore[attr-defined]
        pk.routines.append(fn)
    c = Catalog(schemas=["APP"])
    c.packages[pk.key] = pk
    c.units["pkg_d"] = SPEC + "\n" + BODY
    return c


def test_i1_a_default_of_the_clock_in_a_parameter_always_passed_does_not_count() -> None:
    c = _catalog()
    t = Catalog(schemas=["app"])
    for n, k in (("age", 2), ("age_now", 1)):
        f = Function("pkg_d", n, [Param("p%d" % j, "date") for j in range(k)], "numeric", "select 1", "sql", True,
                     False, "pkg_d.%s" % n, "function")
        t.functions.append(f)
        t.units[n] = f.source
    sel = packages.select("oracle", "postgres", c, t, ["app"], ["pkg_d"], set(), "auto", None, set())
    notes = {fp.name: fp.clock_note for fp in sel.eligible}
    assert notes["pkg_d.age"] == ""  # its default SYSDATE is never evaluated: p_at is always passed
    # age_now calls age without p_at: there the default is evaluated, so it counts
    assert notes["pkg_d.age_now"] == clock.NOTE + "; named in PKG_D.AGE"
    assert any("always passed" in n for fp in sel.eligible if fp.name == "pkg_d.age" for n in fp.notes)


def test_i1_a_standalone_function_with_a_clock_default_is_not_variable() -> None:
    c = Catalog(schemas=["APP"])
    src = "FUNCTION f_age(p_born DATE, p_at DATE DEFAULT SYSDATE) RETURN NUMBER IS BEGIN RETURN p_at - p_born; END;"
    c.units["f_age"] = src
    fp = functions.FnPair("f_age", Function("APP", "F_AGE", [Param("P_BORN", "DATE"), Param("P_AT", "DATE")],
                                            "NUMBER", src), Function("app", "f_age", [], "numeric", "select 1"))
    tcat = Catalog(schemas=["app"])
    runner._clock_function(fp, SimpleNamespace(engine="oracle"), c, set(), set(), tcat, set())
    assert fp.volatile is False and fp.clock_note == ""
    fp.src.source = src.replace("RETURN p_at - p_born", "RETURN SYSDATE - p_born")
    runner._clock_function(fp, SimpleNamespace(engine="oracle"), c, set(), set(), tcat, set())
    assert fp.volatile and fp.clock_note == clock.NOTE + "; named in its own text"


def test_i1_the_readme_says_every_parameter_is_passed() -> None:
    flat = " ".join(README.split())
    assert "a default of a parameter is never evaluated" in flat.lower()


# ---------------------------------------------------------------- I2: the note is true

def test_i2_the_readme_says_what_the_note_names() -> None:
    flat = " ".join(README.split())
    assert "the name occurs somewhere in the body of package" in flat
    assert "names no routine of that package" in flat


# ---------------------------------------------------------------- I3: a CASE expression before LOOP or IF

CASES = """PACKAGE BODY pkg_c AS
  FUNCTION digest(p_long BOOLEAN) RETURN VARCHAR2 IS
    v VARCHAR2(100);
    n PLS_INTEGER := 0;
  BEGIN
    FOR i IN 1 .. CASE WHEN p_long THEN 8 ELSE 7 END
    LOOP
      v := v || TO_CHAR(i);
    END LOOP;
    WHILE n < CASE WHEN p_long THEN 3 ELSE 2 END LOOP
      n := n + 1;
    END LOOP;
    IF CASE WHEN p_long THEN 1 ELSE 0 END = 1 THEN
      v := v || 'L';
    END IF;
    CASE n
      WHEN 3 THEN
        IF v IS NULL THEN v := 'x'; END IF;
      ELSE
        LOOP EXIT; END LOOP;
    END CASE;
    RETURN v;
  END digest;
  FUNCTION after_it(p_s VARCHAR2) RETURN VARCHAR2 IS
  BEGIN
    RETURN UPPER(p_s);
  END after_it;
END pkg_c;"""


def test_i3_a_case_expression_that_ends_before_loop_does_not_hide_the_routines_after_it() -> None:
    m = plsql.parse_body(CASES)
    assert m.problem == ""
    assert [r.name for r in m.routines] == ["digest", "after_it"]
    assert m.routines[0].text.rstrip().endswith("END digest;")
    assert m.routines[1].text.strip().startswith("FUNCTION after_it") and m.routines[1].text.rstrip().endswith(
        "END after_it;")


def test_i3_unclosed_blocks_are_still_reported() -> None:
    assert plsql.parse_body(CASES.replace("  END after_it;\nEND pkg_c;", "")).problem == "a block is not closed by END"
