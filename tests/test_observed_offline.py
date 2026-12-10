"""Third round, without a server: no "same effects" for what was not observed (H1), text at declared and boundary
lengths (H2), the narrowed-parameter note and the empty-string flag for routines compared by their effects (H3, H4),
the errors of a routine that fails on both sides (H5), the exact reason for dynamic SQL (H6), and the small faults
(H8)."""
from __future__ import annotations

import warnings
from typing import Any

from sqlverify import effects, functions, lengths, report, writes
from sqlverify.capture import Captured
from sqlverify.engines.base import Catalog, Column, Function, Package, Param, Table
from sqlverify.engines.oracle import OracleEngine
from sqlverify.verdicts import AGREES, CANNOT, DIFFERENT_EFFECTS, NO_DIFFERENCE, NO_ERROR_ONE_SIDE, ORDER, text

SPEC = "CREATE OR REPLACE PACKAGE doc_pkg AS g_doc VARCHAR2(32767); PROCEDURE add_line(p_text VARCHAR2); END;"
BODY = """CREATE OR REPLACE PACKAGE BODY doc_pkg AS
  g_count PLS_INTEGER := 0;
  PROCEDURE add_line(p_text VARCHAR2) IS
  BEGIN
    g_doc := g_doc || p_text || CHR(10);
    g_count := g_count + 1;
  END;
END;"""


# ---------------------------------------------------------------- H1: what was observed

def test_the_package_variables_a_routine_sets_are_read_on_both_sides() -> None:
    cat = Catalog(schemas=["APP"])
    cat.packages[("app", "doc_pkg")] = Package("APP", "DOC_PKG", SPEC, BODY)
    own = "PROCEDURE add_line(p_text VARCHAR2) IS BEGIN g_doc := g_doc || p_text || CHR(10); g_count := g_count + 1; END;"
    assert effects.state_written("oracle", [("its own text", own)], cat, "DOC_PKG") == ["DOC_PKG.G_COUNT",
                                                                                       "DOC_PKG.G_DOC"]
    # a standalone procedure: only what it assigns as PACKAGE.VARIABLE (a variable of the specification)
    standalone = "PROCEDURE p IS BEGIN doc_pkg.g_doc := NULL; doc_pkg.g_count := 1; END;"
    assert effects.state_written("oracle", [("its own text", standalone)], cat) == ["DOC_PKG.G_DOC"]
    pg = "BEGIN PERFORM set_config('doc_pkg.g_doc', coalesce(current_setting('doc_pkg.g_doc', true), '') || p_text, " \
         "false); SET LOCAL doc_pkg.g_count = 1; END"
    assert effects.state_written("postgres", [("its own text", pg)], Catalog(schemas=[])) == ["doc_pkg.g_count",
                                                                                     "doc_pkg.g_doc"]


class _Run:
    timeout_s = 3

    @staticmethod
    def table_names(side: str, key: tuple) -> str:
        return "%s.%s" % key


def _rp(written: dict | None = None) -> effects.RPair:
    fn = Function("APP", "ADD_LINE", [Param("P_TEXT", "VARCHAR2")], "", kind="procedure")
    tf = Function("app", "add_line", [Param("p_text", "text")], "", kind="procedure")
    rp = effects.RPair("doc_pkg.add_line", "procedure", effects.EFFECTS, effects.Side(fn, list(fn.params),
                       engine="oracle"), effects.Side(tf, list(tf.params), engine="postgres"), inputs=[(0, 0)])
    rp.fp = functions.FnPair("doc_pkg.add_line", fn, tf)
    if written:
        rp.state_written = written
    return rp


def _judge(rp: effects.RPair, runs_by_tid: dict, values: dict | None = None) -> dict:
    run = _Run()
    calls, runs = [], {}
    for tid, pair in runs_by_tid.items():
        c = {"tid": tid, "origin": "edge", "values_from": functions.ORIGIN_TOOL, "values": (values or {}).get(tid, [1])}
        if pair is None:
            c.update(outcome=functions.NOT_FIT, not_fit=[{"side": "target", "index": 0, "parameter": "p_text",
                                                          "value": 0.5, "why": "a fraction (bigint)"}],
                     source={"not_called": "x"}, target={"not_called": "x"}, source_sql="", target_sql="")
            calls.append(c)
            continue
        calls.append(c)
        for side, cp in zip(("source", "target"), pair):
            runs[(tid, side, 1)] = runs[(tid, side, 2)] = cp
    todo = [c for c in calls if c.get("outcome") != functions.NOT_FIT]
    aside = effects.set_aside(rp, todo, runs, run)  # type: ignore[arg-type]
    for c in todo:
        effects._judge_call(rp, c, runs, aside, run, None)  # type: ignore[arg-type]
    rec: dict[str, Any] = {"kind": "procedure", "by_nature": effects._aside_record(aside), "notes": []}
    if rp.state_written:
        rec["package_state_written"] = rp.state_written
    effects._verdict(rec, rp, calls, 0.0, None)
    return rec


def _ok() -> Captured:
    return Captured("BEGIN ... END;", {"kind": "value", "outputs": {}})


def _err(msg: str) -> Captured:
    return Captured("BEGIN ... END;", {"kind": "error", "error": msg})


def _changed() -> Captured:
    from sqlverify.capture import TableChanges
    return Captured("BEGIN ... END;", {"kind": "value", "outputs": {}},
                    {("app", "t"): TableChanges([("ID", "number")], inserted=[[{"dec": "1"}]])})


def test_only_errors_compared_is_no_error_on_one_side() -> None:
    w = {"source": ["DOC_PKG.G_DOC"], "target": ["doc_pkg.g_doc"]}
    rec = _judge(_rp(w), {"e0": (_ok(), _ok()), "e1": (_ok(), _ok()), "e2": (_err("ORA-1"), _err("ERROR: 1"))})
    assert rec["verdict"] == NO_ERROR_ONE_SIDE and rec["verdict_text"] == "NO ERROR ON ONE SIDE IN 3 CALLS"
    assert rec["reason"] == (
        "3 calls, none raised an error on one side only (1 raised one on both sides); only errors were compared: no "
        "call changed a row or handed back a value or rows on either side; the package variables it sets are not "
        "compared (source DOC_PKG.G_DOC; target doc_pkg.g_doc)")
    assert rec["package_state_written"] == w
    assert "package variables set, not compared: source DOC_PKG.G_DOC; target doc_pkg.g_doc" in rec["notes"]
    # the verdict's text keeps the fixed form of the verdicts (NO DIFFERENCE IN n CALLS likewise)
    assert NO_ERROR_ONE_SIDE in AGREES and NO_ERROR_ONE_SIDE in ORDER and text(NO_ERROR_ONE_SIDE, 7) == \
        "NO ERROR ON ONE SIDE IN 7 CALLS"
    assert NO_ERROR_ONE_SIDE in report.MEANING


def test_a_changed_row_keeps_no_difference_with_a_note_on_the_variables() -> None:
    w = {"source": ["DOC_PKG.G_DOC"], "target": []}
    rec = _judge(_rp(w), {"e0": (_changed(), _changed()), "e1": (_ok(), _ok())})
    assert rec["verdict"] == NO_DIFFERENCE
    assert rec["reason"].endswith("; the package variables it sets are not compared (source DOC_PKG.G_DOC)")
    # an error on one side only stays a difference
    rec = _judge(_rp(w), {"e0": (_ok(), _err("ERROR: null value"))})
    assert rec["verdict"] == "ERROR ON ONE SIDE"


# ---------------------------------------------------------------- H3, H4: as for functions

def test_routines_compared_by_effects_get_the_narrowed_note_and_the_empty_string_flag() -> None:
    rec = _judge(_rp(), {"e0": (_changed(), _changed()), "n0": None})
    assert rec["narrowed"] and rec["narrowed"][0]["calls_not_made"] == 1
    assert any(n.startswith("does not fit: parameter p_text") for n in rec["notes"])
    rec = _judge(_rp(), {"e0": (_ok(), _err("ERROR: empty")), "e1": (_changed(), _changed())},
                 {"e0": [""], "e1": ["x"]})
    assert rec["verdict"] == "ERROR ON ONE SIDE" and rec["differs_only_with_empty_string"] is True
    assert "in the calls made, only calls that pass an empty string differ ('')" in rec["reason"]
    assert "which the source reads as NULL" in rec["reason"]


# ---------------------------------------------------------------- H5: every call failed on both sides

def test_the_commonest_errors_and_a_set_up_hint() -> None:
    rec = _judge(_rp(), {"e0": (_err("ORA-06502: buffer too small"), _err("ERROR: not set")),
                         "e1": (_err("ORA-06502: buffer too small"), _err("ERROR: not set"))})
    assert rec["verdict"] == CANNOT
    assert rec["reason"] == (
        "every call failed on both sides; the commonest error on the source (2 of 2 calls): ORA-06502: buffer too "
        "small; the commonest error on the target (2 of 2 calls): ERROR: not set; every call failed with the same "
        "error on each side: the procedure may need its package to be set up by another call first, since each "
        "routine is called in a fresh state")
    assert "may need" not in functions.both_failed_text([("a", "b"), ("c", "b")])


# ---------------------------------------------------------------- H2: text at declared and boundary lengths

def test_declared_sizes_and_the_values_they_give() -> None:
    cat = Catalog(schemas=[])
    cat.tables[("app", "docs")] = Table("APP", "DOCS", [Column("TITLE", "VARCHAR2(80)")])
    texts = ["PROCEDURE p(p_t docs.title%TYPE) IS l_line VARCHAR2(2000); l_n NVARCHAR2(10); l_c VARCHAR2(30 CHAR); "
             "BEGIN NULL; END;"]
    assert lengths.declared_sizes(texts, cat) == [(10, "char"), (30, "char"), (80, ""), (2000, "")]
    vals = lengths.values([(2000, ""), (30, "char")], bytes_counted=True)
    shown = [(lengths.short(v), label) for v, label in vals]
    assert ("'a' x 2000", "2000 one-byte characters (a declared size)") in shown
    assert ("'a' x 2001", "2001 one-byte characters (a declared size + 1)") in shown
    assert ("'é' x 1001", "1001 two-byte characters (2002 bytes, more than the declared 2000)") in shown
    assert not any(label.startswith("16 two-byte") for _, label in shown)  # declared in CHAR: no two-byte value
    assert [lengths.short(v) for v, label in vals if "boundary" in label] == [
        "'a' x 4000", "'a' x 4001", "'a' x 32767", "'a' x 32768", "'é' x 16384"]
    assert not any("two-byte" in label for _, label in lengths.values([(2000, "")], bytes_counted=False)
                   if "boundary" not in label)


def test_long_text_is_never_written_out_in_full() -> None:
    ora = OracleEngine.__new__(OracleEngine)
    ora.sql_text_limit = 4000
    p = Param("P_TEXT", "VARCHAR2")
    lit = ora.literal("a" * 32767, p)
    assert lit.startswith("('aaa") and lit.count(" || ") == 32
    assert lengths.short_sql("BEGIN p(P_TEXT => %s); END;" % lit) == "BEGIN p(P_TEXT => ('a' x 32767)); END;"
    assert ora.literal("a" * 2000, Param("P", "CLOB")).startswith("(TO_CLOB('aaa")
    assert ora.carries("a" * 4001, p, "sql") == "a text of 4001 bytes, more than Oracle's SQL carries (4000 bytes)"
    assert ora.carries("a" * 4001, p, "plsql") == ""
    assert ora.carries("é" * 16384, p, "plsql") == \
        "a text of 32768 bytes, more than a PL/SQL block carries (32767 bytes)"
    assert ora.carries("a" * 40000, Param("P", "CLOB"), "sql") == ""
    call = {"tid": "e1", "origin": "length", "values_from": functions.ORIGIN_LENGTH, "values": ["a" * 32767],
            "source_sql": "SELECT f(%s) FROM dual" % lit, "target_sql": "SELECT f('%s')" % ("a" * 32767),
            "source": {"kind": "value", "value": "a" * 32767, "type": "varchar2"},
            "target": {"kind": "value", "value": "a" * 32767, "type": "text"}, "note": ""}
    shown = functions._show_call(call)
    assert shown["values"] == ["'a' x 32767"] and shown["source"] == "'a' x 32767"
    assert shown["source_sql"] == "SELECT f(('a' x 32767)) FROM dual" and shown["target_sql"] == "SELECT f('a' x 32767)"
    assert len(str(shown)) < 400


def test_length_values_take_their_turn_among_the_sources() -> None:
    assert functions.ORIGIN_LENGTH in functions.TURNS and functions.ORIGINS[0] == functions.ORIGIN_LENGTH
    assert functions.call_origin([functions.ORIGIN_DATA, functions.ORIGIN_LENGTH]) == functions.ORIGIN_LENGTH


# ---------------------------------------------------------------- H6: dynamic SQL

def test_dynamic_sql_of_a_fixed_text_is_quoted() -> None:
    fixed = writes.dynamic_reason("BEGIN EXECUTE IMMEDIATE 'TRUNCATE TABLE audit_log_of_a_very_long_name_indeed_and_more_"
                                  "and_more'; END;", "oracle")
    assert fixed.startswith("dynamic SQL of a fixed text ('TRUNCATE TABLE audit_log_of_a_very_long_name_indeed_and_")
    assert "...')" in fixed and fixed.endswith("so it is left out all the same")
    assert writes.dynamic_reason("BEGIN EXECUTE 'DELETE FROM t'; END", "postgres").startswith(
        "dynamic SQL of a fixed text ('DELETE FROM t')")
    assert writes.dynamic_reason("BEGIN EXECUTE format('DELETE FROM %I', t); END", "postgres") == \
        "dynamic SQL (what it runs is built at run time and cannot be read)"
    assert writes.dynamic_reason("BEGIN EXECUTE IMMEDIATE 'X'; EXECUTE IMMEDIATE v; END;", "oracle") == \
        "dynamic SQL (what it runs is built at run time and cannot be read)"


# ---------------------------------------------------------------- H8

def test_one_call_in_the_singular_and_no_syntax_warning() -> None:
    assert functions.calls_text(1) == "1 call" and functions.fail_text(1) == "1 call fails"
    assert functions.fail_text(2, "statement") == "2 statements fail"
    import sqlverify.engines.postgres as pgmod
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with open(pgmod.__file__, encoding="utf-8") as f:
            compile(f.read(), pgmod.__file__, "exec")
