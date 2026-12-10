"""The polish round of phase 1 and the sign-off workflow of phase 2 working together, offline: the empty-string flag in
both readings, calls set aside (too_long) or not made (not_fit) under the tolerance rules, in Since the last run, in
the sign-off summary, in the acceptance template and in --recheck, and the origin of the arguments (values_from)
wherever a difference is summed up."""
from __future__ import annotations

import json
import os
import tomllib
from typing import Any

from sqlverify import functions, history, report, runner, signoff
from sqlverify.engines.base import Function, Param
from sqlverify.tolerance import EMPTY, Rules
from sqlverify.verdicts import CANNOT, DIFFERENT, ERROR1, NO_DIFFERENCE

RULES = Rules(empty_string_as_null=True, trailing_blanks=True)


def _fp(rules: Rules | None) -> functions.FnPair:
    f = Function("APP", "F", [Param("P", "VARCHAR2")], "VARCHAR2")
    g = Function("app", "f", [Param("p", "varchar")], "varchar")
    fp = functions.FnPair("f", f, g)
    fp.rules = rules
    return fp


def _call(tid: str, arg: Any, s: Any, t: Any, outcome: str, origin: str = functions.ORIGIN_TOOL) -> dict:
    c = {"tid": tid, "origin": "edge", "values": [arg], "values_from": origin, "source_sql": "s(%r)" % (arg,),
         "target_sql": "t(%r)" % (arg,), "outcome": outcome,
         "source": {"kind": "value", "value": s, "type": "VARCHAR2"},
         "target": {"kind": "value", "value": t, "type": "varchar"}}
    if outcome == "too_long":
        c["source"] = {"kind": "error", "error": "ORA-06502: character string buffer too small"}
        c["set_aside"] = "the source's result is longer than its SQL returns (at most 4000 bytes; the other side " \
                         "returned 4500), so it was not compared"
    elif outcome == "error_source":
        c["source"] = {"kind": "error", "error": "ORA-06502: character string buffer too small"}
    elif outcome == "error_target":
        c["target"] = {"kind": "error", "error": "ERROR: invalid input"}
    elif outcome == functions.NOT_FIT:
        c["source"] = c["target"] = {"kind": functions.NOT_FIT}
        c["not_fit"] = [{"side": "target", "index": 0, "parameter": "p", "value": arg, "why": "a date it reads as "
                         "another instant"}]
    return c


def _judge(calls: list, rules: Rules | None = None, name: str = "f") -> dict:
    rec = functions.judge({"notes": [], "empty_string_is_null_on": ["source"]}, _fp(rules), calls, [], 0.0)
    return dict(rec, kind="function", name=name, source="APP." + name.upper(), target="app." + name,
                params=[["P", "VARCHAR2", "varchar"]], returns=["VARCHAR2", "varchar"])


# ---------------------------------------------------------------- the flag in the strict reading and under the rules

def test_the_empty_string_flag_belongs_to_each_reading() -> None:
    # the function returns what it received: NULL on Oracle, '' on PostgreSQL; the rule covers the returned values
    echo = [_call("a", "", None, "", "differs"), _call("b", "x", "x", "x", "same")]
    strict = _judge(echo)
    assert strict["verdict"] == DIFFERENT and strict["differs_only_with_empty_string"] is True
    assert strict["strict"]["differs_only_with_empty_string"] is True
    ruled = _judge(echo, RULES)
    assert ruled["verdict"] == NO_DIFFERENCE and "differs_only_with_empty_string" not in ruled
    assert ruled["strict"]["verdict"] == DIFFERENT and ruled["strict"]["differs_only_with_empty_string"] is True
    assert ruled["calls"][0]["agrees_under"] == EMPTY
    # the function returns something built from what it received: the rule does not cover it, the flag stays
    built = [_call("a", "", "none", "empty", "differs"), _call("b", "x", "x", "x", "same")]
    ruled2 = _judge(built, RULES, "g")
    assert ruled2["verdict"] == DIFFERENT and ruled2["differs_only_with_empty_string"] is True
    assert ruled2["strict"]["differs_only_with_empty_string"] is True
    # a strict difference on an empty string and another covered by a rule: only the reading under the rules is flagged
    mixed = [_call("a", "", "none", "empty", "differs"), _call("b", "x", "x  ", "x", "differs")]
    ruled3 = _judge(mixed, RULES, "h")
    assert "differs_only_with_empty_string" not in ruled3["strict"]
    assert ruled3["verdict"] == DIFFERENT and ruled3["differs_only_with_empty_string"] is True
    res = _res([ruled, ruled2, ruled3], rules_in_force=RULES.describe())
    runner._summarise(res)
    assert res["summary"]["differ_only_with_empty_string"] == 2  # g and h, under the rules
    assert res["summary"]["differ_only_with_empty_string_strict"] == 2  # f and g, strictly
    signoff.finish(res, runner.Settings())
    md = report.markdown(res)
    assert "**2** under the rules in force, 2 in the strict reading" in md


def test_calls_set_aside_or_not_made_are_the_same_in_both_readings() -> None:
    calls = [_call("a", "", None, "", "differs"), _call("b", "big", None, "y" * 4500, "too_long"),
             _call("c", "TS:1582-10-10 00:00:00", None, None, functions.NOT_FIT), _call("d", "x", "x", "x", "same")]
    rec = _judge(calls, RULES)
    assert rec["verdict"] == NO_DIFFERENCE and rec["strict"]["verdict"] == DIFFERENT
    assert rec["calls_set_aside"]["calls"] == 1 and rec["outcomes"]["too_long"] == 1
    assert rec["outcomes"][functions.NOT_FIT] == 1
    assert "1 more set aside" in rec["reason"] and "1 more set aside" in rec["strict"]["reason"]
    assert [c["outcome"] for c in rec["calls"]] == ["differs", "too_long", functions.NOT_FIT, "same"]
    assert "agrees_under" not in rec["calls"][1] and "agrees_under" not in rec["calls"][2]
    # every call that could be judged set aside: CANNOT TELL in both readings, whatever the rules
    only = _judge([_call("b", "big", None, "y" * 4500, "too_long")], RULES)
    assert only["verdict"] == CANNOT and only["strict"]["verdict"] == CANNOT
    assert functions.cannot_tell_too_long(only)


# ---------------------------------------------------------------- since the last run

def _res(objs: list, **extra: Any) -> dict:
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "2026-12-05 10:00:00 UTC",
           "finished": "2026-12-05 10:01:00 UTC", "settings": {"objects": ["views", "functions"]},
           "source": {"endpoint": "oracle://app@h:1521/S", "version": "Oracle 23"},
           "target": {"endpoint": "postgres://app@h:5432/d", "version": "PostgreSQL 17"},
           "rows": {"rows_held_identically": 1, "tables": [{"table": "t1", "status": "identical"}]},
           "objects": objs, "left_out": [], "summary": {}, "rules_in_force": []}
    res.update(extra)
    return res


def _prev(tmp_path: Any, objs: list) -> history.Previous:
    p = os.path.join(str(tmp_path), "prev.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(_res(objs), f)
    return history.load(p)


def _cat(tmp_path: Any, before: dict, now: dict) -> dict:
    sl = history.compare(_prev(tmp_path, [before]), _res([now]))
    return sl["objects"][0]


def test_a_call_set_aside_or_not_made_now_is_no_fix(tmp_path: Any) -> None:
    long_now = _call("b", "big", None, "y" * 4500, "too_long")
    # an earlier version saw the ORA-06502 at the RETURN as an error on one side; this one sets the call aside
    before = _judge([_call("b", "big", None, "y" * 4500, "error_source"), _call("d", "x", "x", "x", "same")])
    assert before["verdict"] == ERROR1
    now = _judge([long_now, _call("d", "x", "x", "x", "same")])
    assert now["verdict"] == NO_DIFFERENCE
    row = _cat(tmp_path, before, now)
    assert row["category"] == history.CHANGED and "not FIXED by that" in row["detail"]
    assert "1 set aside as too long" in row["detail"]
    # a date that an earlier version passed (and that differed) is not made now: no fix either
    before = _judge([_call("c", "TS:1582-10-10 00:00:00", "TS:1582-10-15 00:00:00", "TS:1582-10-10 00:00:00",
                           "differs"), _call("d", "x", "x", "x", "same")])
    now = _judge([_call("c", "TS:1582-10-10 00:00:00", None, None, functions.NOT_FIT),
                  _call("d", "x", "x", "x", "same")])
    row = _cat(tmp_path, before, now)
    assert row["category"] == history.CHANGED and "not made (an argument does not fit)" in row["detail"]
    # a call that differed before and agrees now is a fix, calls set aside elsewhere notwithstanding
    before = _judge([_call("a", "k", "1", "2", "differs"), long_now])
    now = _judge([_call("a", "k", "2", "2", "same"), long_now])
    assert _cat(tmp_path, before, now)["category"] == history.FIXED


def test_cannot_tell_because_too_long_is_neither_new_nor_fixed_by_that_alone(tmp_path: Any) -> None:
    aside = _judge([_call("b", "big", None, "y" * 4500, "too_long")])
    differs = _judge([_call("b", "big", "short", "y" * 4500, "differs")])
    row = _cat(tmp_path, differs, aside)  # D -> C: CHANGED, never FIXED, and the detail says why
    assert row["category"] == history.CHANGED and "set aside as too long" in row["detail"]
    row = _cat(tmp_path, aside, differs)  # the only call that differs now was set aside before: not NEW
    assert row["category"] == history.CHANGED and "not NEW by that" in row["detail"]
    assert history.counted_since(row)  # still counted by --exit-on-new
    # a difference on a call that was compared before is NEW, even when another call was set aside then
    before = _judge([_call("b", "big", None, "y" * 4500, "too_long"), _call("a", "k", "1", "1", "same")])
    now = _judge([_call("b", "big", None, "y" * 4500, "too_long"), _call("a", "k", "1", "2", "differs")])
    assert _cat(tmp_path, before, now)["category"] == history.NEW
    assert _cat(tmp_path, aside, aside)["category"] == history.UNCHANGED


def test_a_row_of_since_the_last_run_gives_the_origins_and_the_flag(tmp_path: Any) -> None:
    before = _judge([_call("a", "", None, None, "same", functions.ORIGIN_DATA)])
    now = _judge([_call("a", "", None, "", "differs", functions.ORIGIN_DATA),
                  _call("b", "", None, "", "differs", functions.ORIGIN_TOOL)])
    row = _cat(tmp_path, before, now)
    assert row["category"] == history.NEW and row["differs_only_with_empty_string"] is True
    assert row["differing_calls_by_origin"] == {functions.ORIGIN_DATA: 1, functions.ORIGIN_TOOL: 1}
    detail = report._since_detail(row)
    assert "in the calls made, only calls that pass an empty string differ" in detail and "from the data 1" in detail


# ---------------------------------------------------------------- the sign-off summary, the template, --recheck

def _signed(objs: list) -> dict:
    res = _res(objs)
    runner._summarise(res)
    signoff.finish(res, runner.Settings())
    return res


def test_the_signoff_summary_counts_the_new_outcomes_the_flag_and_the_origins() -> None:
    empty = _judge([_call("a", "", None, "", "differs", functions.ORIGIN_DATA),
                    _call("n", "TS:1582-10-10 00:00:00", None, None, functions.NOT_FIT)], name="f_empty")
    real = _judge([_call("a", "k", "1", "2", "differs", functions.ORIGIN_LITERAL),
                   _call("b", "big", None, "y" * 4500, "too_long")], name="f_real")
    aside = _judge([_call("b", "big", None, "y" * 4500, "too_long")], name="f_long")
    res = _signed([empty, real, aside])
    so = res["signoff"]
    assert so["differ_only_with_empty_string"] == 1
    assert so["differing_calls_by_origin"] == {functions.ORIGIN_DATA: 1, functions.ORIGIN_LITERAL: 1}
    assert so["cannot_tell"] == 1 and so["cannot_tell_too_long"] == 1
    assert so["calls_set_aside_too_long"] == 2 and so["calls_not_made_argument_does_not_fit"] == 1
    na = {x["name"]: x for x in so["not_accepted"]}
    assert na["f_empty"]["differs_only_with_empty_string"] is True and "differs_only_with_empty_string" not in \
        na["f_real"]
    md = "\n".join(report._signoff(res))
    assert "f_empty (function, DIFFERENT, in the calls made only calls passing '' differ)" in md
    assert "| of them, functions where, in the calls made, only calls that pass an empty string differ | 1 |" in md
    assert "from the data 1" in md and "built around a literal of the function's text 1" in md
    assert "1 cannot tell (of them 1 because every call that could be judged was set aside as too long)" in md
    assert "| function calls not compared | 2 set aside as too long, 1 not made (an argument does not fit) |" in md


def test_the_acceptance_template_notes_the_flag_the_origins_and_the_functions_too_long() -> None:
    empty = _judge([_call("a", "", None, "", "differs", functions.ORIGIN_DATA)], name="f_empty")
    aside = _judge([_call("b", "big", None, "y" * 4500, "too_long")], name="f_long")
    res = _signed([empty, aside])
    t = signoff.template(res, runner.Settings())
    doc = tomllib.loads(t)
    assert [e["object"] for e in doc["accept"]] == ["f_empty"]  # a function that cannot be told is no difference
    assert "# in the calls made, only calls that pass an empty string ('') differ" in t
    assert "# calls that found the difference, by where their arguments come from: from the data 1" in t
    assert "set aside as too long\n#   f_long" in t


def test_recheck_runs_a_function_too_long_again_and_not_an_agreement_with_calls_set_aside(tmp_path: Any) -> None:
    aside = _judge([_call("b", "big", None, "y" * 4500, "too_long")], name="f_long")
    agree = _judge([_call("b", "big", None, "y" * 4500, "too_long"), _call("a", "k", "1", "1", "same")],
                   name="f_agree")
    p = os.path.join(str(tmp_path), "r.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(_res([aside, agree]), f)
    prev = history.load(p)
    assert prev.to_recheck("function", "f_long") and not prev.to_recheck("function", "f_agree")
    assert prev.why_not("function", "f_agree") == "in agreement (NO DIFFERENCE IN 1 CALLS; calls not compared: 1 " \
                                                  "set aside as too long)"
    res: dict = {"not_selected": []}
    assert not runner._chosen("function", "f_agree", runner.Settings(recheck=prev), res)
    assert "calls not compared" in res["not_selected"][0]["why"]


def test_the_list_of_calls_shows_the_rule_and_the_origin_of_the_arguments() -> None:
    rec = _judge([_call("a", "", None, "", "differs", functions.ORIGIN_DATA)], RULES)
    lines = report._calls(rec)
    assert "| call | built as | arguments | source | target | outcome | arguments from |" in lines
    row = [x for x in lines if x.startswith("| a |")][0]
    assert row.endswith("| differs (agrees under empty_string_as_null) | from the data |")


# ---------------------------------------------------------------- after the independent spot check of phase 1

class _Fake:
    """An engine whose calls are answered by `answer(sql, n)` (n: how many times this statement was run before)."""

    def __init__(self, engine: str, answer: Any = None) -> None:
        self.engine = self.dialect = engine
        self.answer = answer
        self.seen: dict[str, int] = {}

    def fits(self, value: Any, param: Param) -> str:
        return ""

    def call_sql(self, fn: Function, args: list) -> str:
        return "CALL %s(%s)" % (fn.name, json.dumps(args))

    def run_rolled_back(self, sql: str, timeout_s: int) -> Any:
        from sqlverify.engines.base import Result
        n = self.seen.get(sql, 0)
        self.seen[sql] = n + 1
        if self.answer is None:
            return Result([("x", "number")], [])
        out = self.answer(sql, n)
        if isinstance(out, Exception):
            return Result(error=str(out))
        return Result([("r", "varchar")], [[out]])

    def reset_package_state(self) -> None:
        pass

    def quote(self, n: str) -> str:
        return '"%s"' % n

    def qname(self, s: str, n: str) -> str:
        return '"%s"."%s"' % (s, n)


def _run(src_answer: Any, tgt_answer: Any, args: list) -> dict:
    fp = _fp(None)
    tuples = [{"tid": "e%d" % i, "origin": "edge", "values": [a], "values_from": functions.ORIGIN_TOOL}
              for i, a in enumerate(args)]
    calls, unstable, _ = functions.run_calls(_Fake("oracle", src_answer), _Fake("postgres", tgt_answer), fp,
                                             tuples, 5)
    rec = functions.judge({"notes": []}, fp, calls, unstable, 0.0)
    return dict(rec, kind="function", name="f", source="APP.F", target="app.f", params=[["P", "VARCHAR2", "varchar"]],
                returns=["VARCHAR2", "varchar"])


def _moving(sql: str, n: int) -> str:
    return "v%d" % n  # another value on every read: a clock or a random value


def test_u1_the_empty_string_flag_looks_at_every_call_not_in_agreement() -> None:
    # differing values only where '' is passed, but an error on one side for an argument without one: not flagged
    rec = _judge([_call("a", "", None, "", "differs"), _call("b", "x", "x", "x", "error_target"),
                  _call("c", "y", "y", "y", "same")])
    assert rec["verdict"] == DIFFERENT and "differs_only_with_empty_string" not in rec
    assert "1 more fails on one side only" in rec["reason"] and "empty string" not in rec["reason"]
    # every call not in agreement passes '': flagged, worded as a statement about the calls made
    rec = _judge([_call("a", "", None, "", "differs"), _call("b", "", "x", "x", "error_target"),
                  _call("c", "y", "y", "y", "same")])
    assert rec["differs_only_with_empty_string"] is True
    assert functions.EMPTY_ONLY == "in the calls made, only calls that pass an empty string differ"
    assert functions.EMPTY_ONLY in rec["reason"]
    # a function that only fails on one side, and only where '' is passed, is flagged and counted too
    err = _judge([_call("b", "", "x", "x", "error_target"), _call("c", "y", "y", "y", "same")], name="g")
    assert err["verdict"] == ERROR1 and err["differs_only_with_empty_string"] is True
    assert functions.EMPTY_ONLY in err["reason"]
    res = _res([rec, err])
    runner._summarise(res)
    assert res["summary"]["differ_only_with_empty_string"] == 2
    signoff.finish(res, runner.Settings())
    md = report.markdown(res)
    assert "Functions that differ where, in the calls made, only calls that pass an empty string differ" in md
    assert "values never tried may still differ" in md


def test_u2_a_stable_one_sided_outcome_is_a_difference_even_when_values_move() -> None:
    # the source's value moves on every read; the target fails on every read: an error on one side, not undefined
    rec = _run(_moving, lambda sql, n: Exception("ERROR: function does not exist"), ["a", "b"])
    assert rec["verdict"] == ERROR1 and rec["unstable_calls"]
    assert "otherwise not repeatable" in rec["reason"] and rec["not_repeatable"]
    assert {c["stable_difference"] for c in rec["calls"]} == {"error on the target"}
    # NULL on the same one side on both reads, a moving value on the other: a difference
    rec = _run(lambda sql, n: None, _moving, ["a"])
    assert rec["verdict"] == DIFFERENT and rec["calls"][0]["stable_difference"] == "NULL on the source"
    assert "otherwise not repeatable" in rec["reason"]
    # only the stable calls count: one moving call on both sides and one stable NULL call
    rec = _run(lambda sql, n: None if "only" in sql else "s%d" % n, _moving, ["only", "both"])
    assert rec["verdict"] == DIFFERENT and rec["reason"].startswith("1 of 2 calls differ")
    assert [c.get("stable_difference") for c in rec["calls"]] == ["NULL on the source", None]
    assert history.found_by_origin(rec) == {functions.ORIGIN_TOOL: 1}
    # values that move on both sides, or a one-sided outcome seen on one read only: undefined, as before
    assert _run(_moving, _moving, ["a"])["verdict"] == "UNDEFINED ON THIS DATA"
    flaky = _run(lambda sql, n: Exception("ORA-01403") if n == 0 else "s", _moving, ["a"])
    assert flaky["verdict"] == "UNDEFINED ON THIS DATA" and "stable_difference" not in flaky["calls"][0]
    # the same one-sided outcome on every run: the category since the last run is UNCHANGED, never NEW or FIXED
    one = _run(_moving, lambda sql, n: Exception("ERROR: boom"), ["a"])
    two = _run(_moving, lambda sql, n: Exception("ERROR: boom"), ["a"])
    assert history.category(one, two)[0] == history.UNCHANGED
    assert history.category(_run(_moving, _moving, ["a"]), two)[0] == history.CHANGED


def test_u3_a_parameter_parsed_as_xml_is_given_small_well_formed_documents() -> None:
    from sqlverify.sources import xml_parsed
    assert xml_parsed("BEGIN RETURN XMLTYPE(p_doc).getStringVal(); END;", ["P_DOC", "P_X"]) == [True, False]
    assert xml_parsed("v := sys.xmltype.createXML(xmldata => p); -- XMLTYPE(q)", ["p", "q"]) == [True, False]
    assert xml_parsed("select xpath('/a', $1::xml)", ["p"]) == [True]
    assert xml_parsed("select xmlparse(document p_doc)", ["p_doc"]) == [True]
    assert xml_parsed("select cast(p AS XML), xml_is_well_formed(q)", ["p", "q"]) == [True, True]
    assert xml_parsed("select cast(pp as xml), x_p::xml, 'xmltype(p)'", ["p"]) == [False]
    f = Function("APP", "F", [Param("P_DOC", "CLOB"), Param("P_N", "NUMBER")], "VARCHAR2",
                 "FUNCTION f(p_doc CLOB, p_n NUMBER) RETURN VARCHAR2 IS BEGIN "
                 "RETURN XMLTYPE(p_doc).extract('/a/text()').getStringVal(); END;")
    g = Function("app", "f", [Param("p_doc", "text"), Param("p_n", "numeric")], "text",
                 "select (xpath('/a/text()', p_doc::xml))[1]::text")
    fp = functions.FnPair("f", f, g)
    assert functions.xml_parameters(fp) == [0]
    from sqlverify.engines.base import Catalog
    out = functions.build_tuples(_Fake("oracle"), Catalog(schemas=["APP"]), set(), fp, {}, _Fake("postgres"))
    docs = [t["values"][0] for t in out["tuples"] if t["values"][0] in functions.XML_DOCS]
    assert set(docs) == set(functions.XML_DOCS) and functions.XML_DOCS == [
        "<a/>", "<a>1</a>", '<r k="v"><a>1</a><b>2</b></r>']
    firsts = []
    for d in docs:
        if d not in firsts:
            firsts.append(d)
    assert firsts == functions.XML_DOCS  # in a fixed order
    assert not any(isinstance(t["values"][1], str) and t["values"][1].startswith("<") for t in out["tuples"])
    assert any("parsed as XML by the function's text: P_DOC; 3 small" in n for n in out["notes"])
    assert {t["values_from"] for t in out["tuples"] if t["values"][0] in functions.XML_DOCS} <= {
        functions.ORIGIN_TOOL}


def test_u4_a_fraction_for_an_oracle_integer_type_is_said_to_become_a_whole_number_on_its_side() -> None:
    from sqlverify.engines.oracle import OracleEngine
    ora = OracleEngine.__new__(OracleEngine)
    why = ora.fits({"dec": "0.7"}, Param("p", "PLS_INTEGER"))
    assert "round" not in why and "this side turns it into a whole number" in why
    f = Function("APP", "F", [Param("P", "PLS_INTEGER")], "NUMBER")
    g = Function("app", "f", [Param("p", "numeric")], "numeric")
    probs = functions.fit_problems(ora, _Fake("postgres"), functions.FnPair("f", f, g), [{"dec": "1.5"}])
    assert [(x["side"], x["why"]) for x in probs] == [
        ("source", "a fraction (PLS_INTEGER holds whole numbers only; the source turns it into a whole number)")]


def test_u5_pieces_of_patterns_are_labelled_as_literals_of_the_text() -> None:
    from sqlverify.sources import search_literals
    assert "0-9" in search_literals("BEGIN RETURN REGEXP_SUBSTR(p, '[0-9]+'); END;")
    readme = open(os.path.join(os.path.dirname(__file__), "..", "README.md"), encoding="utf-8").read()
    assert "pieces\n   of its patterns included" in readme and "such as `0-9` from `'[0-9]+'`" in readme
