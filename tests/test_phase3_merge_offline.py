"""Phase 3 merged with the last rounds of phase 2, offline: the routines of phase 3 read the clock routine by routine
(`packages.ClockReach`) where the source is Oracle, and the plan summary of --plan-only counts the standalone
procedures paired."""
from __future__ import annotations

from types import SimpleNamespace

from sqlverify import clock, effects, packages, report
from sqlverify.engines.base import Catalog, Function, Package, Param
from sqlverify.match import pair

SPEC = """PACKAGE pkg_o AS
  FUNCTION calm(p_n NUMBER, p_o OUT NUMBER) RETURN NUMBER;
  FUNCTION moody(p_n NUMBER, p_o OUT NUMBER) RETURN NUMBER;
END pkg_o;"""
BODY = """PACKAGE BODY pkg_o AS
  FUNCTION stamp RETURN NUMBER IS
  BEGIN
    RETURN TO_NUMBER(TO_CHAR(SYSDATE, 'SS'));
  END stamp;
  FUNCTION calm(p_n NUMBER, p_o OUT NUMBER) RETURN NUMBER IS
  BEGIN
    p_o := p_n * 2;
    RETURN p_n;
  END calm;
  FUNCTION moody(p_n NUMBER, p_o OUT NUMBER) RETURN NUMBER IS
  BEGIN
    p_o := stamp;
    RETURN p_n;
  END moody;
END pkg_o;"""


def _catalogs() -> tuple[Catalog, Catalog]:
    pk = Package("APP", "PKG_O", SPEC, BODY, "VALID", "VALID")
    for i, n in enumerate(("CALM", "MOODY"), 1):
        fn = Function("APP", n, [Param("P_N", "NUMBER", "IN"), Param("P_O", "NUMBER", "OUT")], "NUMBER", "", "plsql",
                      True, False, "", "function", "PKG_O")
        fn.subprogram_id = i  # type: ignore[attr-defined]
        pk.routines.append(fn)
    c = Catalog(schemas=["APP"])
    c.packages[pk.key] = pk
    c.units["pkg_o"] = SPEC + "\n" + BODY
    t = Catalog(schemas=["app"])
    for n in ("calm", "moody"):
        f = Function("pkg_o", n, [Param("p_n", "numeric")], "numeric", "begin p_o := p_n * 2; return p_n; end",
                     "plpgsql", True, False, "1", "function")
        f.all_params = [Param("p_n", "numeric", "IN"), Param("p_o", "numeric", "OUT")]  # type: ignore[attr-defined]
        t.functions.append(f)
        t.units[n] = f.source
    return c, t


def test_package_routines_of_phase_3_carry_the_routine_by_routine_reading_of_the_clock() -> None:
    c, t = _catalogs()
    sel = packages.select("oracle", "postgres", c, t, ["app"], ["pkg_o"], set(), "auto", None, set())
    notes = {x["name"]: x["clock_note"] for x in sel.paired}
    assert notes["pkg_o.calm"] == ""  # the package names SYSDATE, but not on calm's way
    assert notes["pkg_o.moody"] == clock.NOTE + "; named in PKG_O.STAMP"
    eng = SimpleNamespace(engine="oracle", supports_effects=True)
    teng = SimpleNamespace(engine="postgres", supports_effects=True)
    left = {x["name"]: x["reason"] for x in sel.left_out}
    plan = effects.select(eng, teng, c, t, t, left, pair([], [], ["APP"], ["app"]), sel, False, {}, None, sel.reach)
    got = {rp.name: (rp.mode, rp.fp.clock_note) for rp in plan.pairs}
    assert got["pkg_o.calm"] == (effects.OUTPUTS, "")
    assert got["pkg_o.moody"] == (effects.OUTPUTS, clock.NOTE + "; named in PKG_O.STAMP")


def _proc(schema: str, name: str, params: list, kind: str = "procedure") -> Function:
    return Function(schema, name, params, "", "", "plsql", True, False, "", kind)


def test_standalone_procedures_are_paired_for_the_plan_and_counted_in_its_summary() -> None:
    s = Catalog(schemas=["APP"])
    s.functions += [_proc("APP", "P_ONE", [Param("P_A", "NUMBER")]), _proc("APP", "P_SOLO", [])]
    t = Catalog(schemas=["app"])
    t.functions += [_proc("app", "p_one", [Param("p_a", "numeric")]), _proc("app", "p_extra", [])]
    pp = effects.pair_procedures("oracle", "postgres", s, t, pair([], [], ["APP"], ["app"]), {}, None)
    assert [(m, how) for m, _, _, how in pp["pairs"]] == [("p_one", "same name")]
    assert pp["left_out"] == [{"kind": "procedure", "name": "p_solo", "reason": "no counterpart on the target"}]
    assert pp["target_only"] == ["p_extra"]
    res = {"pairing": {"by": "name", "procedures": {"on_both": 1, "source_only": 1, "target_only": 1,
                                                    "door": False}}, "rows": {}}
    text = "\n".join(report._plan_summary(res))
    assert "| procedures | 1 | 1 | 1 | - |" in text
    assert "not all given: not compared" in text
    res["pairing"]["procedures"]["door"] = True
    assert "would be compared by their effects" in "\n".join(report._plan_summary(res))
