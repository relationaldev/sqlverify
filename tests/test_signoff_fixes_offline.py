"""The fix round of the sign-off workflow, offline: a same-verdict change of evidence is CHANGED, by a fingerprint
over everything an object found (G1); floating values compared at the built-in tolerance are shown per object and
counted (G2); the sign-off summary names how many differences it leaves out, and the record holds the schemas read
and the previous report's path (G3); an evidence row lists only the columns that differ (G5). G4 (the README's
answers) is checked in tests/test_readme.py and below where the README states a behaviour."""
from __future__ import annotations

import itertools
import json
import os
import re
from typing import Any, Callable

import pytest

from sqlverify import fingerprint, functions, history, report, runner, signoff, views
from sqlverify.compare import compare_results
from sqlverify.engines.base import Engine, Function, Param, Result, View
from sqlverify.tolerance import Rules
from sqlverify.verdicts import DIFFERENT, NO_DIFFERENCE, SAME

README = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "README.md"), encoding="utf-8").read()


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: Any) -> None:
    monkeypatch.setattr(views, "READ_GAP_S", 0.0)
    monkeypatch.setattr(functions, "SECOND_PASS_GAP_S", 0.0)


# ---------------------------------------------------------------- helpers

def _fp(rules: Rules | None = None, rtype: str = "NUMBER", ttype: str = "numeric") -> functions.FnPair:
    fp = functions.FnPair("f", Function("APP", "F", [Param("P", "NUMBER")], rtype),
                          Function("app", "f", [Param("p", "numeric")], ttype))
    fp.rules = rules
    return fp


def _call(arg: Any, s: Any, t: Any, outcome: str, st: str = "NUMBER", tt: str = "numeric") -> dict:
    return {"tid": "e%s" % arg, "origin": "edge", "values": [arg], "values_from": functions.ORIGIN_TOOL,
            "source_sql": "s(%s)" % arg, "target_sql": "t(%s)" % arg, "outcome": outcome,
            "source": {"kind": "value", "value": s, "type": st}, "target": {"kind": "value", "value": t, "type": tt}}


def _fn(calls: list, rules: Rules | None = None, name: str = "f") -> dict:
    rec = functions.judge({"notes": []}, _fp(rules), calls, [], 0.0)
    return dict(rec, kind="function", name=name, source="APP.F", target="app.f", params=[["P", "NUMBER", "numeric"]],
                returns=["NUMBER", "numeric"])


class _ViewStub(Engine):
    def __init__(self, engine: str, columns: list, rows: Callable[[int], list]) -> None:
        super().__init__(None)
        self.engine = engine
        self.cols = columns
        self.rows = rows
        self.reads = itertools.count()

    def run(self, sql: str) -> Result:
        if sql.endswith("WHERE 1 = 0"):
            return Result(list(self.cols), [])
        return Result(list(self.cols), self.rows(next(self.reads)))


def _view(cols: list, src: list, tgt: list, rules: Rules | None = None, tcols: list | None = None) -> dict:
    v = View("APP", "V")
    rec = views.compare_view(_ViewStub("oracle", cols, lambda n: src), _ViewStub("postgres", tcols or cols,
                                                                                   lambda n: tgt), v, v, rules)
    return dict(rec, name="v")


def _res(objs: list, **extra: Any) -> dict:
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "2026-12-05 10:00:00 UTC",
           "finished": "2026-12-05 10:01:00 UTC", "settings": {"objects": ["views", "functions"]},
           "source": {"endpoint": "oracle://app@h:1521/S", "version": "Oracle 23", "schemas": ["APP"]},
           "target": {"endpoint": "postgres://app@h:5432/d?schema=app", "version": "PostgreSQL 17",
                      "schemas": ["app"], "package_schemas": ["pkg_price"]},
           "rows": {"rows_held_identically": 1, "tables": [{"table": "t1", "status": "identical"}]},
           "objects": objs, "left_out": [], "summary": {}, "rules_in_force": []}
    res.update(extra)
    return res


def _prev(tmp_path: Any, objs: list, name: str = "prev.json") -> history.Previous:
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(_res(objs), f)
    return history.load(p)


# ---------------------------------------------------------------- G1: other evidence under the same verdict

def test_g1_a_function_whose_wrong_value_changed_is_changed_not_unchanged() -> None:
    before = _fn([_call(1, 80, None, "differs"), _call(2, 5, 5, "same")])
    after = _fn([_call(1, 80, 0, "differs"), _call(2, 5, 5, "same")])
    assert before["verdict"] == after["verdict"] == DIFFERENT
    assert before["fingerprint"]["sha256"] != after["fingerprint"]["sha256"]
    cat, detail = history.category(before, after)
    assert cat == history.CHANGED
    assert detail.startswith("the same verdict (DIFFERENT), other evidence: 1 calls that differed before now differ "
                             "otherwise")
    # a call that agreed before differs now; one that differed agrees now
    again = _fn([_call(1, 80, 80, "same"), _call(2, 5, 6, "differs")])
    detail = history.category(before, again)[1]
    assert "1 calls differ that agreed before" in detail and "1 calls that differed before agree now" in detail
    # the same calls in another order: the same fingerprint, UNCHANGED
    same = _fn([_call(2, 5, 5, "same"), _call(1, 80, None, "differs")])
    assert same["fingerprint"] == before["fingerprint"]
    assert history.category(before, same) == (history.UNCHANGED, DIFFERENT)


def test_g1_the_fingerprint_covers_every_call_not_the_evidence_shown() -> None:
    many = [_call(i, i, i + 1, "differs") for i in range(12)]
    a = _fn(many)
    b = _fn(many[:11] + [_call(11, 11, 99, "differs")])  # only the twelfth call, never in the evidence shown, moved
    assert len(a["evidence"]["differing_calls"]) == 5
    assert a["fingerprint"]["items"] == 12 and a["fingerprint"]["sha256"] != b["fingerprint"]["sha256"]
    assert history.category(a, b)[0] == history.CHANGED


def test_g1_each_reading_has_its_own_fingerprint() -> None:
    rules = Rules(significant_digits=3)
    calls = [_call(1, {"dec": "1.0001"}, {"dec": "1.0002"}, "differs"), _call(2, 7, 9, "differs")]
    rec = _fn(calls, rules)
    assert rec["verdict"] == DIFFERENT and rec["fingerprint"]["items"] == 1  # the call under the rule agrees
    assert rec["strict"]["fingerprint"]["items"] == 2
    assert "fingerprint" not in _fn([_call(1, 2, 2, "same")])  # an object in agreement has none


def test_g1_a_view_with_other_rows_in_the_same_columns_is_changed() -> None:
    cols = [("ID", "NUMBER"), ("PRICE", "NUMBER"), ("NOTE", "VARCHAR2")]
    src = [[1, 10, "a"], [2, 20, "b"], [3, 30, "c"]]
    one = _view(cols, src, [[1, 11, "a"], [2, 20, "b"], [3, 30, "c"]])
    two = _view(cols, src, [[1, 10, "a"], [2, 21, "b"], [3, 30, "c"]])  # the same column, another row
    three = _view(cols, src, [[1, 12, "a"], [2, 20, "b"], [3, 30, "c"]])  # the same row, another value
    for o in (one, two, three):
        assert o["verdict"] == DIFFERENT and o["evidence"]["differing_columns"] == ["PRICE"]
    cat, detail = history.category(one, two)
    assert cat == history.CHANGED and "2 rows on one side only that were not before" in detail
    assert history.category(one, three)[0] == history.CHANGED
    rerun = _view(cols, list(reversed(src)), [[3, 30, "c"], [2, 20, "b"], [1, 11, "a"]])  # another order
    assert rerun["fingerprint"] == one["fingerprint"]
    assert history.category(one, rerun) == (history.UNCHANGED, DIFFERENT)


def test_g1_an_earlier_report_without_fingerprints_is_unchanged_with_a_note(tmp_path: Any) -> None:
    now = _fn([_call(1, 80, 0, "differs")])
    old = {k: v for k, v in _fn([_call(1, 80, None, "differs")]).items() if k != "fingerprint"}
    old["strict"] = {k: v for k, v in old["strict"].items() if k != "fingerprint"}
    sl = history.compare(_prev(tmp_path, [old]), _res([now]))
    assert sl["objects"][0]["category"] == history.UNCHANGED
    assert any("holds no fingerprints" in n and "cannot be seen" in n for n in sl["notes"])


def test_g1_exit_on_new_stops_on_a_same_verdict_change(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_fn([_call(1, 80, None, "differs")])])
    res = _res([_fn([_call(1, 80, 0, "differs")])])
    runner._summarise(res)
    signoff.finish(res, runner.Settings(previous=prev, exit_on_new=True))
    assert res["since_last_run"]["counts"][history.CHANGED] == 1 and res["exit_code"] == 1
    res = _res([_fn([_call(1, 80, None, "differs")])])
    runner._summarise(res)
    signoff.finish(res, runner.Settings(previous=prev, exit_on_new=True))
    assert res["since_last_run"]["counts"][history.UNCHANGED] == 1 and res["exit_code"] == 0
    md = report.markdown(res)
    assert "Compared with `%s`" % prev.path in md  # the path as given


def test_g1_the_readme_states_the_definition_of_changed_and_the_fingerprint() -> None:
    assert "the same verdict with other evidence" in README
    assert "`--exit-on-new` counts every object that differs now, is not accepted, and is NEW, CHANGED or" in README
    assert "sorted before they are hashed (SHA-256)" in README


# ---------------------------------------------------------------- G2: floating values against exact numbers

class _Calls:
    def __init__(self, engine: str, typ: str, answer: Callable[[str], Any]) -> None:
        self.engine = self.dialect = engine
        self.typ = typ
        self.answer = answer

    def fits(self, value: Any, param: Param) -> str:
        return ""

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL %s" % json.dumps(args)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        return Result([("r", self.typ)], [[self.answer(sql)]])

    def reset_package_state(self) -> None:
        pass


def test_g2_a_function_shows_the_pairs_that_agreed_only_at_the_float_tolerance() -> None:
    exact = {"1": {"dec": "0.1234567890123"}, "2": {"dec": "2"}}
    flt = {"1": 0.12345678904, "2": 2.0}
    src = _Calls("oracle", "NUMBER", lambda sql: exact[json.loads(sql[5:])[0]])
    tgt = _Calls("postgres", "float8", lambda sql: flt[json.loads(sql[5:])[0]])
    for rules, n in ((None, None), (Rules(significant_digits=15), 15)):
        fp = _fp(rules, "NUMBER", "float8")
        calls, unstable, _ = functions.run_calls(src, tgt, fp, [{"tid": "a", "origin": "edge", "values": ["1"]},
                                                                {"tid": "b", "origin": "edge", "values": ["2"]}], 5)
        rec = functions.judge({"notes": []}, fp, calls, unstable, 0.0)
        assert rec["verdict"] == NO_DIFFERENCE  # the built-in tolerance governs, with or without the rule
        ft = rec["float_tolerance"]
        assert ft["value_pairs"] == 2 and ft["agreed_only_at_tolerance"] == 1
        if n:
            assert ft["significant_digits"] == 15 and ft["would_differ_at_significant_digits"] == 1
    note = report.float_note(ft)
    assert "1 of them agreed only because of that tolerance" in note and "the built-in tolerance governs" in note


def test_g2_a_view_shows_the_pairs_and_the_summary_counts_the_objects() -> None:
    cols, tcols = [("ID", "NUMBER"), ("R", "NUMBER")], [("ID", "NUMBER"), ("R", "float8")]
    src = [[1, {"dec": "0.3333333333333"}], [2, {"dec": "0.5"}], [3, None]]
    tgt = [[1, 0.33333333334], [2, 0.5], [3, None]]
    rec = _view(cols, src, tgt, tcols=tcols)
    assert rec["verdict"] == SAME
    assert rec["float_tolerance"]["value_pairs"] == 2 and rec["float_tolerance"]["agreed_only_at_tolerance"] == 1
    plain = _view([("ID", "NUMBER")], [[1]], [[1]])
    assert "float_tolerance" not in plain
    res = _res([dict(rec, kind="view", name="v", verdict_text="SAME ON 3", reason=""),
                dict(plain, kind="view", name="w", verdict_text="SAME ON 1", reason="")])
    runner._summarise(res)
    signoff.finish(res, runner.Settings())
    assert res["signoff"]["objects_with_float_values_compared"] == 1
    assert res["signoff"]["objects_agreeing_only_at_float_tolerance"] == 1
    md = report.markdown(res)
    row = [ln for ln in md.splitlines() if ln.startswith("| v | view | SAME ON 3 |")][0]
    assert "2 value pairs compared as 64-bit floating values" in row and "1 of them agreed only" in row
    assert "| objects where floating values agreed only at the built-in tolerance | 1 (of 1 objects" in md


# ---------------------------------------------------------------- G3: the summary and the record

def test_g3_the_summary_says_how_many_differences_it_does_not_name_and_records_schemas_and_path(
        tmp_path: Any) -> None:
    objs = [_fn([_call(1, 1, 2, "differs")], name="f%02d" % i) for i in range(34)]
    prev = _prev(tmp_path, [])
    res = _res(objs)
    runner._summarise(res)
    signoff.finish(res, runner.Settings(previous=prev))
    md = "\n".join(report._signoff(res))
    assert "f29 (function, DIFFERENT)" in md and "f30 (function" not in md
    assert "; and 4 more, not named here: report.json lists them all (signoff.not_accepted)" in md
    assert len(res["signoff"]["not_accepted"]) == 34
    rec = res["signoff"]["record"]
    assert rec["source"]["schemas"] == ["APP"] and rec["target"]["schemas"] == ["app"]
    assert rec["target"]["package_schemas"] == ["pkg_price"]
    assert rec["previous_report"]["path"] == prev.path and rec["previous_report"]["sha256"] == prev.sha256
    assert "schemas read: APP" in md and "package schemas read: pkg_price" in md and prev.path in md
    assert "report.json lists them all (signoff.not_accepted)" in README


# ---------------------------------------------------------------- G4: what the README answers

def test_g4_the_readme_answers_naming_columns_the_template_the_last_full_run_and_another_target() -> None:
    assert "which is lower case and without its schema" in README
    assert "compared ignoring case (`[\"discount\"]` and `[\"DISCOUNT\"]` are the same)" in README
    assert "Whether an entry names columns is your choice" in README
    assert '"The last full run" is the most recent run made without `--recheck`' in README
    assert "may be given a report made against another target database" in README


def test_g4_entry_columns_are_matched_ignoring_case(tmp_path: Any) -> None:
    from sqlverify import acceptance
    p = os.path.join(str(tmp_path), "a.toml")
    with open(p, "w", encoding="utf-8") as f:
        f.write('[[accept]]\nobject = "V"\ncolumns = ["price"]\nreason = "r"\nby = "b"\n')
    res = {"objects": [{"kind": "view", "name": "v", "verdict": DIFFERENT, "verdict_text": DIFFERENT,
                        "evidence": {"differing_columns": ["PRICE"]}}], "left_out": []}
    import datetime as dt
    acceptance.apply(acceptance.load(p), res, dt.date(2026, 12, 5))
    assert res["objects"][0].get("accepted")


def test_g4_recheck_against_another_target_says_so(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_fn([_call(1, 1, 2, "differs")])])
    now = _res([_fn([_call(1, 1, 2, "differs")])])
    now["target"]["endpoint"] = "postgres://app@other:5432/d?schema=app"
    sl = history.compare(prev, now)
    assert any(n.startswith("the target differs: before postgres://app@h:5432/d") for n in sl["notes"])


# ---------------------------------------------------------------- G5: evidence rows list only what differs

def test_g5_an_evidence_row_lists_only_the_columns_whose_two_values_differ() -> None:
    cols = [("ID", "NUMBER"), ("A", "VARCHAR2"), ("B", "VARCHAR2")]
    src = [[1, "x", None], [2, "y", "p"]]
    tgt = [[1, "X", None], [2, "y", "q"]]
    rec = _view(cols, src, tgt)
    assert rec["evidence"]["differing_columns"] == ["A", "B"]
    assert {tuple(p["columns"]) for p in rec["evidence"]["pairs"]} == {("A",), ("B",)}
    md = "\n".join(report._object(dict(rec, kind="view", name="v")))
    rows = [ln for ln in md.splitlines() if re.match(r"^\| \d+ \|", ln)]
    assert rows and all("None" not in ln and "NULL" not in ln for ln in rows), rows
    assert len(rows) == 2
    # under the rules: a column that agrees under a rule in force is not listed either
    rules = Rules(trailing_blanks=True)
    src2 = [[1, "x ", "p"]]
    tgt2 = [[1, "x", "q"]]
    rec = _view(cols, src2, tgt2, rules)
    assert rec["evidence"]["pairs"][0]["columns"] == ["B"]
    assert rec["strict"]["evidence"]["pairs"][0]["columns"] == ["A", "B"]


def test_fingerprint_module_is_order_independent() -> None:
    a = fingerprint.of_rows([[1, "a"], [2, "b"]], [[1, "c"]], ["X"], [3, [], []])
    b = fingerprint.of_rows([[2, "b"], [1, "a"]], [[1, "c"]], ["X"], [3, [], []])
    assert a == b and a["items"] == 3 and len(a["rows"]) == 3
    assert compare_results([("A", "number")], [[1]], [("A", "float8")], [[1.0]]).float_pairs == 1


def test_g1_a_function_not_repeatable_keeps_its_fingerprint_while_its_values_move() -> None:
    def rec(moving: int) -> dict:
        c = _call(1, moving, None, "error_target")
        c["target"] = {"kind": "error", "error": "ERROR: division by zero"}
        c["stable_difference"] = "error on the target"
        unstable = [{"tid": "e1", "side": "source", "first": {}, "second": {}, "sql": "s"}]
        r = functions.judge({"notes": []}, _fp(), [c], unstable, 0.0)
        return dict(r, kind="function", name="f")
    a, b = rec(1000), rec(1001)
    assert a["verdict"] == "ERROR ON ONE SIDE" and a["not_repeatable"]
    assert a["fingerprint"] == b["fingerprint"] and history.category(a, b)[0] == history.UNCHANGED
