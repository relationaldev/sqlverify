"""The second fix round of the sign-off workflow, offline.

F1: an object whose text reaches a clock or a random value is variable by nature, whatever its two reads showed: its
verdict is what its calls or reads show, with a note; its fingerprint keeps only what is stable; in Since the last
run a move of its values alone is never NEW, FIXED or CHANGED. F2: the sentence of the exit code is true for
--exit-on-new. F3: a row whose columns agree under different rules is matched, not shown as evidence. F4: every object
not run is NOT RUN NOW, as many as the summary counts. F5: --plan-only and a run say why a package routine has no
verdict. F6: accepted objects new or changed since the last run are listed in the sign-off summary."""
from __future__ import annotations

import itertools
import json
import os
from typing import Any

import pytest

from sqlverify import acceptance, clock, fingerprint, functions, history, report, runner, signoff, tolerance, views
from sqlverify.compare import compare_results
from sqlverify.engines.base import Catalog, Engine, Function, Result, View
from sqlverify.tolerance import Rules
from sqlverify.verdicts import DIFFERENT, NO_DIFFERENCE, SAME, UNDEFINED

README = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8").read()
ALL = Rules(significant_digits=15, trailing_blanks=True, empty_string_as_null=True, timestamps_to_the_second=True)


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: Any) -> None:
    monkeypatch.setattr(views, "READ_GAP_S", 0.0)
    monkeypatch.setattr(functions, "SECOND_PASS_GAP_S", 0.0)


# ---------------------------------------------------------------- F1: variable by nature

def test_f1_every_clock_and_random_source_of_both_engines_is_found_on_either_side() -> None:
    oracle = ["SYSDATE", "SYSTIMESTAMP", "CURRENT_DATE", "CURRENT_TIMESTAMP", "LOCALTIMESTAMP", "CURRENT_TIMESTAMP(3)",
              "DBMS_RANDOM.VALUE", "dbms_random.string('x', 8)", "SYS_GUID()", "DBMS_CRYPTO.RANDOMBYTES(16)"]
    postgres = ["now()", "clock_timestamp()", "statement_timestamp()", "transaction_timestamp()", "timeofday()",
                "random()", "random(1, 6)", "random_normal()", "gen_random_uuid()", "gen_random_bytes(8)",
                "uuid_generate_v4()", "CURRENT_TIMESTAMP", "LOCALTIMESTAMP", "CURRENT_DATE", "localtime",
                "'now'::timestamp", "timestamp 'today'", "CAST(' Tomorrow ' AS date)", "'yesterday'::date"]
    for x in oracle + postgres:
        text = "SELECT %s AS v FROM t" % x
        assert clock._direct(text), x
        # on either side, and through what a text names
        cat = Catalog(schemas=["app"])
        cat.units = {"f_code": "function f_code return number is begin return %s; end;" % x}
        cat.views = {("app", "v"): View("app", "v", "select f_code() c from t")}
        vs, us = clock.reaching(cat)
        assert vs == {("app", "v")} and us == {"f_code"}, x
        assert clock.function_reaches("return f_code() + 1", us, cat.units)
    for x in ("price * 2", "'a now b'", "-- now()\n price", "/* sysdate */ price", "'sysdate'"):
        assert not clock._direct("SELECT %s FROM t" % x), x


class CodeStub(Engine):
    """A side whose function returns a code of the current minute (`minute`), plus `offset` (a port that is off by
    one), or NULL (`null`): the same on both reads of one run, another on the next run."""

    def __init__(self, engine: str, minute: list, offset: int = 0, null: bool = False) -> None:
        super().__init__(None)
        self.engine, self.minute, self.offset, self.null = engine, minute, offset, null

    def call_sql(self, fn: Function, values: list) -> str:
        return "SELECT f()"

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        return Result([("F", "NUMBER")], [[None if self.null else self.minute[0] * 7919 % 1000 + self.offset]])


def _code_run(minute: int, volatile: bool = True, null: bool = False, name: str = "f_code") -> dict:
    clock_now = [minute]
    fp = functions.FnPair(name, Function("APP", name.upper(), [], "NUMBER"), Function("app", name, [], "numeric"))
    fp.volatile = volatile
    tuples = {"tuples": [{"tid": "n0", "origin": "none", "values": []}], "data_from": "", "notes": []}
    rec = functions.check_function(CodeStub("oracle", clock_now), CodeStub("postgres", clock_now, 1, null), fp,
                                   tuples, 5)
    tolerance.mark_strict(rec)
    return dict(rec, name=name)


def test_f1_a_function_of_the_current_minute_is_unchanged_on_every_run_though_its_values_move() -> None:
    runs = [_code_run(m) for m in (17, 18, 19)]
    for r in runs:
        # the two reads of a run agree: the verdict is what the calls show, with the note
        assert r["verdict"] == DIFFERENT and not r.get("unstable_calls")
        assert r["variable_by_nature"] == clock.NOTE and clock.NOTE in r["reason"]
        assert r["fingerprint"]["items"] == 0
    assert runs[0]["calls"][0]["source"] != runs[1]["calls"][0]["source"] != runs[2]["calls"][0]["source"]
    assert len({r["fingerprint"]["sha256"] for r in runs}) == 1
    for a, b in ((runs[0], runs[1]), (runs[1], runs[2])):
        cat, detail = history.category(a, b)
        assert cat == history.UNCHANGED and "neither new, fixed nor changed" in detail
    # without the reading of its text, the same function was CHANGED on every run (the fault)
    plain = [_code_run(m, volatile=False) for m in (17, 18)]
    assert history.category(plain[0], plain[1])[0] == history.CHANGED


def test_f1_a_move_of_the_values_alone_between_verdicts_is_never_new_fixed_or_changed() -> None:
    d = _code_run(17)
    agree = dict(d, verdict=NO_DIFFERENCE, verdict_text="NO DIFFERENCE IN 1 CALLS", calls=[
        dict(d["calls"][0], outcome="same")])
    agree.pop("fingerprint")
    undefined = dict(d, verdict=UNDEFINED, verdict_text=UNDEFINED)
    undefined.pop("fingerprint")
    for a, b in itertools.permutations((d, agree, undefined), 2):
        assert history.category(a, b)[0] == history.UNCHANGED, (a["verdict"], b["verdict"])
    # the flag of either run decides (a previous report of an earlier version has none)
    old = {k: v for k, v in d.items() if k != "variable_by_nature"}
    assert history.category(old, _code_run(18))[0] == history.UNCHANGED


def test_f1_the_stable_part_is_kept_and_a_change_of_it_is_changed_never_new_or_fixed() -> None:
    nulls = [_code_run(m, null=True, name="f_null") for m in (17, 18)]
    for r in nulls:
        assert r["verdict"] == DIFFERENT and r["calls"][0]["stable_difference"] == "NULL on the target"
        assert r["fingerprint"]["items"] == 1
    assert nulls[0]["fingerprint"] == nulls[1]["fingerprint"]
    assert history.category(nulls[0], nulls[1])[0] == history.UNCHANGED
    values = _code_run(19, name="f_null")  # the NULL repaired: the values differ, nothing is stable
    cat, detail = history.category(nulls[1], values)
    assert cat == history.CHANGED and "1 before that are not there now" in detail
    cat, detail = history.category(values, nulls[0])
    assert cat == history.CHANGED and "1 not there before" in detail


class _ViewStub(Engine):
    def __init__(self, engine: str, rows: list) -> None:
        super().__init__(None)
        self.engine = engine
        self.rows_ = rows

    def run(self, sql: str) -> Result:
        cols = [("ID", "NUMBER"), ("CODE", "NUMBER")]
        if sql.endswith("WHERE 1 = 0"):
            return Result(cols, [])
        return Result(cols, self.rows_)


def _code_view(minute: int, volatile: bool = True, rules: Rules | None = None) -> dict:
    v = View("APP", "V")
    s = [[1, minute * 7919 % 1000], [2, minute * 7919 % 1000]]
    t = [[1, minute * 7919 % 1000 + 1], [2, minute * 7919 % 1000 + 1]]
    rec = views.compare_view(_ViewStub("oracle", s), _ViewStub("postgres", t), v, v, rules, volatile)
    tolerance.mark_strict(rec)
    return dict(rec, name="v_code")


def test_f1_a_view_of_the_current_minute_keeps_no_row_in_its_fingerprint() -> None:
    a, b = _code_view(17), _code_view(18)
    for r in (a, b):
        assert r["verdict"] == DIFFERENT and r["variable_by_nature"] and clock.NOTE in r["reason"]
        assert r["fingerprint"] == fingerprint.of_variable_view() and "rows" not in r["fingerprint"]
    assert history.category(a, b)[0] == history.UNCHANGED
    assert history.category(_code_view(17, False), _code_view(18, False))[0] == history.CHANGED
    with_rules = _code_view(17, rules=ALL)
    assert with_rules["fingerprint"] == with_rules["strict"]["fingerprint"] == fingerprint.of_variable_view()


def test_f1_exit_on_new_is_not_stopped_by_a_function_of_the_clock(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_code_run(17)])
    res = _res([_code_run(18)])
    signoff.finish(res, runner.Settings(previous=prev, exit_on_new=True))
    assert res["since_last_run"]["objects"][0]["category"] == history.UNCHANGED
    assert res["exit_code"] == 0
    assert res["signoff"]["variable_by_nature"] == res["signoff"]["variable_by_nature_and_differ_not_accepted"] == 1
    assert "| 1 objects, of which 1 differ and are not accepted |" in report.markdown(res)


def test_f1_the_readme_says_what_is_true_of_two_runs() -> None:
    flat = " ".join(README.split())
    assert "variable by nature" in flat
    assert "never its values" in flat
    assert "the values of an object variable by nature may differ" in flat.lower()


# ---------------------------------------------------------------- F2: the sentence of the exit code

def _res(objs: list, **extra: Any) -> dict:
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "2026-12-05 10:00:00 UTC",
           "finished": "2026-12-05 10:01:00 UTC", "settings": {"objects": ["views", "functions"]},
           "source": {"endpoint": "oracle://app@h:1521/S", "version": "Oracle 23", "schemas": ["APP"]},
           "target": {"endpoint": "postgres://app@h:5432/d?schema=app", "version": "PostgreSQL 17",
                      "schemas": ["app"]},
           "rows": {"rows_held_identically": 1, "tables": [{"table": "t1", "status": "identical"}]},
           "objects": objs, "left_out": [], "summary": {"verdicts": {}, "left_out": {}, "differ": 0,
                                                        "same_with_type_change": 0},
           "rules_in_force": []}
    res.update(extra)
    return res


def _prev(tmp_path: Any, objs: list, name: str = "prev.json", **extra: Any) -> history.Previous:
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(_res(objs, **extra), f)
    return history.load(p)


def _view_obj(name: str, verdict: str, cols: list | None = None, sha: str = "x") -> dict:
    o = {"kind": "view", "name": name, "verdict": verdict, "verdict_text": verdict, "reason": "",
         "source": "APP." + name.upper(), "target": "app." + name, "evidence": {"differing_columns": cols or ["X"]}}
    if verdict == DIFFERENT:
        o["fingerprint"] = {"sha256": sha, "items": 1}
    return o


def test_f2_with_exit_on_new_and_exit_code_0_the_sentence_names_what_remains(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_view_obj("v_a", DIFFERENT), _view_obj("v_b", DIFFERENT)])
    res = _res([_view_obj("v_a", DIFFERENT), _view_obj("v_b", DIFFERENT)])
    signoff.finish(res, runner.Settings(previous=prev, exit_on_new=True))
    assert res["exit_code"] == 0
    meaning = res["exit_code_meaning"]
    assert "nothing differs" not in meaning
    assert meaning.startswith("nothing new or changed since the previous report differs that is not accepted")
    assert "2 differences not accepted remain, none new or changed (UNCHANGED 2)" in meaning
    md = report.markdown(res)
    assert "Exit code **0**: nothing new or changed since the previous report" in md
    assert "| exit code | 0: nothing new or changed" in md
    assert res["signoff"]["exit_code_meaning"] == meaning
    # a new difference: exit code 1, and the sentence counts it
    res = _res([_view_obj("v_a", DIFFERENT), _view_obj("v_b", DIFFERENT, sha="y")])
    signoff.finish(res, runner.Settings(previous=prev, exit_on_new=True))
    assert res["exit_code"] == 1 and res["exit_code_meaning"].startswith("1 objects differ, are not accepted, and "
                                                                         "are new or changed")
    # without the option, the sentence of before
    res = _res([_view_obj("v_a", DIFFERENT)])
    signoff.finish(res, runner.Settings())
    assert res["exit_code_meaning"] == "1 objects differ"
    res = _res([])
    signoff.finish(res, runner.Settings())
    assert res["exit_code_meaning"] == "nothing differs"
    assert "Exit code **0**: nothing differs." in report.markdown(res)


# ---------------------------------------------------------------- F3: rows that need two rules

def test_f3_a_row_whose_columns_agree_under_two_different_rules_is_matched() -> None:
    cols = [("ID", "NUMBER"), ("UNIT", "NUMBER"), ("NOTE", "VARCHAR2"), ("CODE", "CHAR"), ("F", "BINARY_DOUBLE")]
    tcols = [("id", "numeric"), ("unit", "numeric"), ("note", "text"), ("code", "text"), ("f", "double precision")]
    # row 1: the digits rule (1.5 against 1.50000000000000001: rounded at 15 digits, both are 1.5) and the empty
    # string; row 2: the empty string and a float that agrees at the built-in tolerance only; row 3: trailing blanks
    # and the digits rule; row 4 differs for real (2 against 3)
    src = [[1, "1.5", None, "A1    ", 0.1], [2, "0.25", None, "B2    ", 0.3], [3, "3.333333333333333333", "c", "C3    ",
                                                                            0.5], [4, "2", "d", "D4    ", 0.7]]
    tgt = [[1, "1.50000000000000001", "", "A1    ", 0.1], [2, "0.25", "", "B2    ", 0.3 * (1 + 1e-12)],
           [3, "3.33333333333333", "c", "C3", 0.5], [4, "3", "d", "D4", 0.7]]
    dec = lambda rows: [[{"dec": str(r[0])}, {"dec": r[1]}] + r[2:] for r in rows]  # noqa: E731
    v = View("APP", "V")

    class Stub(Engine):
        def __init__(self, c: list, rows: list) -> None:
            super().__init__(None)
            self.c, self.rows_ = c, rows

        def run(self, sql: str) -> Result:
            return Result(list(self.c), [] if sql.endswith("WHERE 1 = 0") else self.rows_)
    rec = views.compare_view(Stub(cols, dec(src)), Stub(tcols, dec(tgt)), v, v, ALL)
    assert rec["strict"]["verdict"] == DIFFERENT and rec["verdict"] == DIFFERENT
    ev = rec["evidence"]
    assert ev["differing_rows"] == [1, 1], ev  # only row 4 is left on each side
    assert ev["differing_columns"] == ["UNIT"]
    assert all(p["columns"] for p in ev.get("pairs", [])), ev["pairs"]
    assert [p["columns"] for p in ev["pairs"]] == [["UNIT"]]
    assert rec["agree_only_under"]["significant_digits"] == 2 and rec["agree_only_under"]["empty_string_as_null"] == 2
    assert rec["agree_only_under"]["trailing_blanks"] == 1  # row 3; row 4 is not matched, so not counted
    # each rule alone leaves the rows that need another rule: never fewer rows than with all of them
    for one in (Rules(significant_digits=15), Rules(empty_string_as_null=True), Rules(trailing_blanks=True)):
        r1 = views.compare_view(Stub(cols, dec(src)), Stub(tcols, dec(tgt)), v, v, one)
        assert r1["evidence"]["differing_rows"][0] >= 2


def test_f3_rows_are_matched_as_a_maximum_whatever_the_keys() -> None:
    fams = [("exact", "exact"), ("exact", "exact"), ("text", "text")]
    s = [[{"dec": "1"}, {"dec": "1.5"}, None], [{"dec": "2"}, {"dec": "2.000000000000000001"}, "x  "]]
    t = [[{"dec": "1"}, {"dec": "1.500000000000000001"}, ""], [{"dec": "2"}, {"dec": "2"}, "x"]]
    rs, rt, pairs = tolerance.match_rows(s, t, fams, ALL)
    assert rs == [] and rt == [] and len(pairs) == 2


# ---------------------------------------------------------------- F4: every object not run, in both places

def test_f4_objects_not_run_now_and_not_in_the_previous_report_are_listed(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_view_obj("v_a", DIFFERENT), _view_obj("v_same", SAME)],
                 left_out=[{"kind": "view", "name": "v_left", "reason": "reads tables whose rows differ"}])
    not_sel = [{"kind": "view", "name": "v_same", "why": "--recheck: in agreement"},
               {"kind": "view", "name": "v_left", "why": "--recheck: not compared"},
               {"kind": "function", "name": "f_gone", "why": "--recheck: not compared"}]
    res = _res([_view_obj("v_a", DIFFERENT)], not_selected=not_sel)
    signoff.finish(res, runner.Settings(previous=prev, recheck=prev))
    rows = {r["name"]: r for r in res["since_last_run"]["objects"]}
    assert res["since_last_run"]["counts"][history.NOT_RUN_NOW] == len(not_sel) == res["signoff"]["not_run"]
    assert res["signoff"]["since_last_run"]["not_run_now"] == 3
    assert "left out: reads tables" in rows["v_left"]["detail"]
    assert "not in the previous report" in rows["f_gone"]["detail"]
    md = report.markdown(res)
    assert "3 not run (in Since the last run: 3 NOT RUN NOW) |" in md


def test_f4_a_kind_not_compared_now_is_named_apart(tmp_path: Any) -> None:
    fn = dict(_view_obj("f", DIFFERENT), kind="function")
    prev = _prev(tmp_path, [_view_obj("v_a", DIFFERENT), fn])
    res = _res([_view_obj("v_a", DIFFERENT)], settings={"objects": ["views"]})
    signoff.finish(res, runner.Settings(previous=prev, objects=("views",)))
    sl = res["signoff"]["since_last_run"]
    assert sl["not_run_now"] == 1 and sl["not_run_now_kind_not_compared"] == 1 and res["signoff"]["not_run"] == 0
    assert "of them 1 of a kind not compared now (--objects)" in report.markdown(res)


def test_f4_not_selected_holds_each_object_once() -> None:
    res: dict = {}
    s = runner.Settings(only=["^nothing$"])
    assert not runner._chosen("function", "f", s, res) and not runner._chosen("function", "f", s, res)
    assert len(res["not_selected"]) == 1


# ---------------------------------------------------------------- F5: why a package routine has no verdict

class _Sel:
    packages = {"PKG": {"how": "a schema per package"}}
    rows = [{"name": "pkg.f", "package": "PKG", "kind": "function", "target": "pkg.f"},
            {"name": "pkg.p", "package": "PKG", "kind": "procedure", "target": "pkg.p",
             "left_out": "a procedure (procedures are not compared in this version)"},
            {"name": "pkg.g", "package": "PKG", "kind": "function", "target": "pkg.g"}]


def test_f5_plan_only_and_a_run_give_the_true_reason_of_each_routine() -> None:
    plan = runner._package_summary(_Sel(), {"objects": [], "plan_only": True})
    st = {r["name"]: report._routine_status(r) for r in plan["routines"]}
    assert st["pkg.f"] == st["pkg.g"] == "paired: compared in a run (plan only, nothing was compared)"
    assert st["pkg.p"] == "left out: a procedure (procedures are not compared in this version)"
    assert not any("--only" in x for x in st.values())
    ran = runner._package_summary(_Sel(), {"objects": [{"name": "pkg.f", "package": "PKG", "verdict": SAME,
                                                        "verdict_text": "SAME ON 1"}],
                                           "not_selected": [{"kind": "function", "name": "pkg.g",
                                                             "why": "--only or --exclude"}]})
    st = {r["name"]: report._routine_status(r) for r in ran["routines"]}
    assert st == {"pkg.f": "SAME ON 1", "pkg.p": "left out: a procedure (procedures are not compared in this version)",
                  "pkg.g": "not run: --only or --exclude"}


# ---------------------------------------------------------------- F6: accepted objects that changed

def test_f6_accepted_objects_new_or_changed_since_the_last_run_are_listed_for_review(tmp_path: Any) -> None:
    path = os.path.join(str(tmp_path), "a.toml")
    with open(path, "w", encoding="utf-8") as f:
        for n in ("v_a", "v_b", "v_c"):
            f.write('[[accept]]\nobject = "%s"\nreason = "known"\nby = "the administrator"\n\n' % n)
    acc = acceptance.load(path)
    prev = _prev(tmp_path, [_view_obj("v_a", DIFFERENT), _view_obj("v_b", DIFFERENT), _view_obj("v_c", SAME)])
    res = _res([_view_obj("v_a", DIFFERENT), _view_obj("v_b", DIFFERENT, sha="other"), _view_obj("v_c", DIFFERENT)])
    signoff.finish(res, runner.Settings(acceptance=acc, previous=prev, exit_on_new=True))
    assert res["exit_code"] == 0
    acc_changed = res["signoff"]["accepted_changed_since_last_run"]
    assert [(x["name"], x["category"]) for x in acc_changed] == [("v_b", history.CHANGED), ("v_c", history.NEW)]
    md = report.markdown(res)
    assert "| of them, new, changed or appeared since the last run (an administrator reviews each" in md
    assert "2: v_b (view, CHANGED" in md
    res = _res([_view_obj("v_a", DIFFERENT)])
    signoff.finish(res, runner.Settings(acceptance=acc))
    assert res["signoff"]["accepted_changed_since_last_run"] is None


def test_f6_the_readme_qualifies_the_repair_sentence_and_names_the_review() -> None:
    flat = " ".join(README.split())
    assert "counts with `--exit-on-new` when no acceptance entry covers the object" in flat
    assert "accepted_changed_since_last_run" in flat


def test_f3_two_values_that_agree_at_15_digits_differ_strictly() -> None:
    c = compare_results([("A", "NUMBER")], [[{"dec": "1.5"}]], [("a", "numeric")], [[{"dec": "1.50000000000000001"}]])
    assert len(c.only_source) == 1


def test_a_run_that_did_not_try_a_table_or_a_constant_is_not_clean_and_keeps_its_exit_code() -> None:
    failed = dict(_view_obj("t:insert", NO_DIFFERENCE), kind="trigger", verdict="CANNOT TELL", verdict_text="CANNOT TELL",
                  table="t", event="insert", compared_by="statements", every_statement_failed=3, reason="every statement failed on both sides; the "
                  "commonest error on the source (3 of 3 statements): ORA-12899: too long")
    few = dict(_view_obj("f", NO_DIFFERENCE), constants_not_tried=[{"parameter": "p", "tried": 240, "of": 300, "not_tried": ["x"]}])
    failed["refused_with"] = "ORA-20001: no such user"
    for more, said in (([], ""), ([failed], "1 table and event: every statement was refused on both sides, so what the triggers do was not "
                                  "compared; most often: ORA-20001: no such user (1) (where the application's own check refuses it: give the "
                                  "account that the tool logs in with its row in the application's own user table on both copies, or make a "
                                  "row that the check lets through; or accept each, with --write-acceptance)"),
                       ([few], "not every constant of the texts was tried as the value of a parameter: f (p: 240 of 300)")):
        res = _res([_view_obj("v_a", NO_DIFFERENCE)] + more)
        signoff.finish(res, runner.Settings())
        assert res["exit_code"] == 0 and res["signoff"]["why_not_clean"] == ([said] if said else []), res["signoff"]
        md = report.markdown(res)
        assert said in md and ("ORA-12899: too long" in md) is (more == [failed])
