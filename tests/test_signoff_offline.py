"""Phase 2, the sign-off workflow, offline: the acceptance file (items 1, 2), the tolerance rules (3), entries that no
longer fit (4), the comparison with the last run (5), recheck (6), the start of an acceptance file (7), the sign-off
summary (8), repeatability (9) and nothing else changing without the new options (10). The same workflow against
live engines is in tests/test_signoff_live.py."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import itertools
import json
import os
import re
import tomllib
from typing import Any, Callable

import pytest

from sqlverify import acceptance, clock, cli, functions, history, report, runner, signoff, tolerance, views
from sqlverify.engines.base import Catalog, Engine, Function, Param, Result, View
from sqlverify.tolerance import DIGITS, EMPTY, SECONDS, TRAILING, Rules
from sqlverify.verdicts import CANNOT, DIFFERENT, ERROR1, NO_DIFFERENCE, SAME, SHAPE, UNDEFINED, text

ALL = Rules(significant_digits=15, trailing_blanks=True, empty_string_as_null=True, timestamps_to_the_second=True)


def _write(tmp_path: Any, body: str, name: str = "accept.toml") -> str:
    p = os.path.join(str(tmp_path), name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return p


GOOD = """
[rules]
significant_digits = 12
trailing_blanks = true

[[accept]]
object = "v_orders"
columns = ["total", "TAX"]
reason = "digits beyond the second decimal"
by = "the database administrator"
until = 2030-06-30

[[accept]]
object = "pkg_price.label(number)"
kind = "function"
reason = "known"
by = "the database administrator"
"""


# ---------------------------------------------------------------- item 1: the acceptance file

def test_a_valid_file_is_read_with_its_rules_entries_and_digest(tmp_path: Any) -> None:
    p = _write(tmp_path, GOOD)
    a = acceptance.load(p)
    assert a.rules == Rules(significant_digits=12, trailing_blanks=True)
    assert a.rules.in_force() == [DIGITS, TRAILING]
    assert [e.object for e in a.entries] == ["v_orders", "pkg_price.label(number)"]
    assert a.entries[0].columns == ["total", "TAX"] and a.entries[0].until == dt.date(2030, 6, 30)
    assert a.entries[1].kind == "function"
    assert a.sha256 == hashlib.sha256(open(p, "rb").read()).hexdigest()
    assert a.describe()["file"] == "accept.toml"


@pytest.mark.parametrize("body, words", [
    ('[[accept]]\nobject = "v"\nby = "me"\n', ['entry 1 (object = "v") has no reason']),
    ('[[accept]]\nobject = "v"\nreason = "  "\nby = "me"\n', ['entry 1 (object = "v") has an empty reason']),
    ('[[accept]]\nobject = "v"\nreason = "r"\nby = ""\n', ['entry 1 (object = "v") has an empty by']),
    ('[[accept]]\nobject = "a"\nreason = "r"\nby = "x"\n[[accept]]\nobject = "b"\nreason = ""\nby = ""\n'
     '[[accept]]\nobject = "c"\nreason = ""\nby = "x"\n',
     ['entry 2 (object = "b") has an empty reason and an empty by', 'entry 3 (object = "c") has an empty reason']),
    ('[[accept]]\nobject = "v"\nreason = "r"\nby = "x"\nwho = "y"\n', ['entry 1 (object = "v")', 'unknown key "who"']),
    ('[[accept]]\nreason = "r"\nby = "x"\n', ["entry 1 has no object"]),
    ('[[accept]]\nobject = "f"\nkind = "function"\ncolumns = ["a"]\nreason = "r"\nby = "x"\n',
     ['entry 1 (object = "f")', "columns apply to a view only"]),
    ('[[accept]]\nobject = "v"\ncolumns = []\nreason = "r"\nby = "x"\n', ["columns must be a list of one or more"]),
    ('[[accept]]\nobject = "v"\nkind = "table"\nreason = "r"\nby = "x"\n', ["kind must be view or function"]),
    ('[[accept]]\nobject = "v"\nreason = "r"\nby = "x"\nuntil = 2027-01-01T10:00:00\n', ["until must be a date"]),
    ('[[accept]]\nobject = "v"\nreason = "r"\nby = "x"\nuntil = "next year"\n', ["until must be a date written"]),
    ('[[accept]]\nobject = "V"\nreason = "r"\nby = "x"\n[[accept]]\nobject = "v "\nkind = "view"\nreason = "r"\n'
     'by = "x"\n', ['entry 2 (object = "v")', "names the same object as entry 1"]),
    ('[rules]\nsignificant_digits = 0\n', ["significant_digits must be a whole number from 1 to 100"]),
    ('[rules]\nsignificant_digits = true\n', ["significant_digits must be a whole number"]),
    ('[rules]\ntrailing_blanks = "yes"\n', ["trailing_blanks must be true or false"]),
    ('[rules]\ntrailing = true\n', ['unknown rule "trailing"']),
    ('[accepted]\nobject = "v"\n', ['holds "accepted"']),
    ('[[accept]]\nobject = "v"\nreason = "r\n', ["is not valid TOML"]),
])
def test_a_file_that_cannot_be_used_is_refused_naming_the_entry(tmp_path: Any, body: str, words: list[str]) -> None:
    p = _write(tmp_path, body)
    with pytest.raises(acceptance.AcceptanceError) as e:
        acceptance.load(p)
    for w in words:
        assert w in str(e.value), str(e.value)


def test_a_refused_file_stops_the_run_with_exit_code_2_before_any_connection(tmp_path: Any, monkeypatch: Any,
                                                                            capsys: Any) -> None:
    p = _write(tmp_path, '[[accept]]\nobject = "v_x"\nreason = ""\nby = "me"\n')
    monkeypatch.setattr(cli, "run", lambda *a: pytest.fail("the run must not start"))
    code = cli.main(["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d", "--out",
                     str(tmp_path / "out"), "--accept", p])
    assert code == 2
    assert 'entry 1 (object = "v_x") has an empty reason' in capsys.readouterr().err
    assert cli.main(["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d", "--out",
                     str(tmp_path / "out"), "--accept", str(tmp_path / "missing.toml")]) == 2


# ---------------------------------------------------------------- item 3: the tolerance rules, value by value

def _u(a: Any, b: Any, fa: str, fb: str, rules: Rules = ALL) -> str:
    return tolerance.agrees_under(a, b, fa, fb, rules)


def test_significant_digits_round_half_away_from_zero_and_keep_sign_zero_and_exponent() -> None:
    r = Rules(significant_digits=5)
    assert _u({"dec": "1.23454"}, {"dec": "1.2345"}, "exact", "exact", r) == DIGITS
    assert _u({"dec": "1.23455"}, {"dec": "1.2346"}, "exact", "exact", r) == DIGITS  # a tie away from zero
    assert _u({"dec": "1.23455"}, {"dec": "1.2345"}, "exact", "exact", r) == ""  # rounding, not cutting
    assert _u({"dec": "-1.23455"}, {"dec": "-1.2346"}, "exact", "exact", r) == DIGITS
    assert _u({"dec": "-1.2345"}, {"dec": "1.2345"}, "exact", "exact", r) == ""  # the sign
    assert _u({"dec": "0"}, {"dec": "0.000000001"}, "exact", "exact", r) == ""  # zero only with zero
    assert _u({"dec": "1.5E+10"}, {"dec": "1.5E+11"}, "exact", "exact", r) == ""  # the exponent
    assert _u({"dec": "99999.5"}, {"dec": "100000"}, "exact", "exact", r) == DIGITS  # rounds up to 1.0000E+5
    assert _u({"dec": "1234567"}, {"dec": "1234568"}, "exact", "exact", r) == ""  # two whole numbers
    assert _u(1234567, {"dec": "1234567.4"}, "exact", "exact", r) == DIGITS  # one has a fraction
    assert _u(0.1 + 0.2, {"dec": "0.3"}, "float", "exact", r) == DIGITS
    o = "5.01539815222173339199296084469863616366"
    assert _u({"dec": o}, {"dec": "5.015398152221733392"}, "exact", "exact", Rules(significant_digits=19)) == DIGITS
    assert _u({"dec": o}, {"dec": "5.015398152221733392"}, "exact", "exact", Rules(significant_digits=21)) == ""
    assert _u({"dec": "1.5"}, "1.5", "exact", "text", r) == ""  # a number against a text: never


def test_trailing_blanks_only_at_the_end_and_only_u0020() -> None:
    r = Rules(trailing_blanks=True)
    assert _u("A1    ", "A1", "text", "text", r) == TRAILING
    assert _u(" ", "", "text", "text", r) == TRAILING
    assert _u(" A1", "A1", "text", "text", r) == ""  # leading
    assert _u("A 1", "A1", "text", "text", r) == ""  # inside
    assert _u("A1\t", "A1", "text", "text", r) == ""  # a tab
    assert _u("A1 ", "A1", "text", "text", r) == ""  # a no-break space
    assert _u("a ", "A", "text", "text", r) == ""  # case still counts
    assert _u(" ", None, "text", "text", r) == ""


def test_empty_string_as_null_only_against_the_empty_string() -> None:
    r = Rules(empty_string_as_null=True)
    assert _u(None, "", "text", "text", r) == EMPTY
    assert _u("", None, "text", "text", r) == EMPTY
    assert _u(None, " ", "text", "text", r) == ""
    assert _u(None, " ", "text", "text", ALL) == ""  # rules are never chained
    assert _u(None, {"dec": "0"}, "exact", "exact", r) == ""


def test_timestamps_to_the_second_cut_or_rounded_never_more() -> None:
    r = Rules(timestamps_to_the_second=True)
    t = "timestamp"
    assert _u("TS:2024-01-15 10:00:00.7", "TS:2024-01-15 10:00:00", t, t, r) == SECONDS  # cut (Oracle CAST to DATE)
    assert _u("TS:2024-01-15 10:00:00.7", "TS:2024-01-15 10:00:01", t, t, r) == SECONDS  # rounded (timestamp(0))
    assert _u("TS:2024-01-15 10:00:00.4", "TS:2024-01-15 10:00:01", t, t, r) == ""  # .4 rounds down
    assert _u("TS:2024-01-15 10:00:00.1", "TS:2024-01-15 10:00:00.9", t, t, r) == SECONDS  # one whole second
    assert _u("TS:2024-01-15 10:00:00.9", "TS:2024-01-15 10:00:01.8", t, t, r) == ""  # two seconds
    assert _u("TS:2024-03-10 23:59:59.6", "TS:2024-03-11 00:00:00", t, t, r) == SECONDS  # rounded over midnight
    assert _u("TS:2024-01-15 10:00:00.7", "TS:2024-01-15 11:00:00.7", t, t, r) == ""  # an hour
    assert _u("TS:2024-01-15 10:00:00", "TS:2024-01-16 10:00:00", t, t, r) == ""
    assert _u("T:10:00:00.5", "T:10:00:01", "time", "time", r) == SECONDS
    assert _u("TS:2024-01-15 10:00:00.7", "2024-01-15 10:00:00", "text", "text", r) == ""  # a date compared as text


def test_function_results_are_read_under_the_rules() -> None:
    v = lambda x, t: {"kind": "value", "value": x, "type": t}  # noqa: E731
    assert tolerance.call_rule(v(None, "VARCHAR2"), v("", "varchar"), ALL) == EMPTY
    assert tolerance.call_rule(v("TS:2024-01-01 10:00:00.4", "TIMESTAMP"), v("TS:2024-01-01 10:00:00", "timestamp"),
                               ALL) == SECONDS
    assert tolerance.call_rule(v("TS:2024-01-01 10:00:00", "TIMESTAMP"), v("2024-01-01 10:00:00 ", "varchar"),
                               ALL) == TRAILING  # a date against a text is compared as text
    assert tolerance.call_rule({"kind": "error", "error": "x"}, v("", "varchar"), ALL) == ""


# ---------------------------------------------------------------- item 3: rows of a view, with traps

FAMS2 = [("exact", "exact"), ("exact", "exact")]


def test_a_rule_covered_difference_mixed_with_a_real_one_leaves_only_the_real_one() -> None:
    names = ["unit", "qty"]
    src = [[{"dec": "3.333333333333333333333333333333333333333"}, {"dec": "3"}],
           [{"dec": "1.071428571428571428571428571428571428571"}, {"dec": "7"}]]
    tgt = [[{"dec": "3.3333333333333333333"}, {"dec": "3"}], [{"dec": "1.0714285714285714286"}, {"dec": "8"}]]
    rest_s, rest_t, pairs = tolerance.match_rows(src, tgt, FAMS2, ALL)
    assert len(pairs) == 1 and len(rest_s) == len(rest_t) == 1
    assert tolerance.count_rules(pairs, FAMS2, ALL) == {DIGITS: 1}
    assert tolerance.differing_columns(rest_s, rest_t, names, FAMS2, ALL) == ["qty"]  # not unit
    ev = tolerance.pair_evidence(rest_s, rest_t, [1], FAMS2, ALL)
    assert ev == [(src[1], tgt[1])]


def test_rows_are_matched_by_the_best_pairing_not_the_first() -> None:
    fams = [("text", "text")]
    # source '' could take either target; ' ' only the first: a greedy first choice would leave one unmatched
    rest_s, rest_t, pairs = tolerance.match_rows([[""], [" "]], [[" "], [None]], fams,
                                                 Rules(trailing_blanks=True, empty_string_as_null=True))
    assert not rest_s and not rest_t and len(pairs) == 2


class ViewStub(Engine):
    """One view whose rows are made anew at every read (n: the number of the read)."""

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


def _view(cols: list, src: list, tgt: list, rules: Rules | None = ALL, volatile: bool = False,
          tcols: list | None = None) -> dict:
    v = View("APP", "V")
    return views.compare_view(ViewStub("oracle", cols, lambda n: src if not callable(src) else src(n)),
                              ViewStub("postgres", tcols or cols, lambda n: tgt if not callable(tgt) else tgt(n)),
                              v, v, rules, volatile)


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: Any) -> None:
    monkeypatch.setattr(views, "READ_GAP_S", 0.0)
    monkeypatch.setattr(functions, "SECOND_PASS_GAP_S", 0.0)


def test_a_view_gives_both_readings_and_counts_per_rule() -> None:
    cols = [("ID", "NUMBER"), ("CODE", "CHAR"), ("NOTE", "VARCHAR2"), ("MADE", "TIMESTAMP")]
    src = [[1, "A1    ", None, "TS:2024-01-15 10:00:00.7"], [2, "B2    ", "x", "TS:2024-01-15 11:00:00"]]
    tgt = [[1, "A1", "", "TS:2024-01-15 10:00:01"], [2, "B2", "x", "TS:2024-01-15 11:00:00"]]
    rec = _view(cols, src, tgt)
    assert rec["verdict"] == SAME and rec["verdict_text"] == "SAME ON 2"
    assert rec["strict"]["verdict"] == DIFFERENT and rec["strict"]["evidence"]["differing_columns"] == [
        "CODE", "NOTE", "MADE"]
    assert rec["agree_only_under"] == {DIGITS: 0, TRAILING: 2, EMPTY: 1, SECONDS: 1}
    strict = _view(cols, src, tgt, rules=None)
    assert strict["verdict"] == DIFFERENT and "strict" not in strict  # no rule: the record of before


def test_a_rule_never_hides_a_difference_of_another_kind_in_a_view() -> None:
    cols = [("ID", "NUMBER"), ("CODE", "CHAR"), ("NOTE", "VARCHAR2")]
    src = [[1, "A1    ", None], [2, " B2", None], [3, "C3", None]]
    tgt = [[1, "A1", ""], [2, "B2", ""], [3, "C3", " "]]
    rec = _view(cols, src, tgt)
    assert rec["verdict"] == DIFFERENT
    assert rec["evidence"]["differing_columns"] == ["CODE", "NOTE"]
    assert rec["reason"].startswith("2 rows differ")
    assert rec["agree_only_under"][TRAILING] == 1 and rec["agree_only_under"][EMPTY] == 1


def test_rules_never_change_a_row_count_or_a_column_name() -> None:
    cols = [("ID", "NUMBER"), ("CODE", "CHAR")]
    rec = _view(cols, [[1, "A1  "], [2, "B2  "]], [[1, "A1"]])
    assert rec["verdict"] == SHAPE and "rows: source 2, target 1" in rec["reason"]
    rec = _view(cols, [[1, "A1  "]], [[1, "A1"]], tcols=[("ID", "numeric"), ("KODE", "varchar")])
    assert rec["verdict"] == SHAPE


def test_a_view_that_reaches_a_clock_is_undefined_even_when_its_two_results_agree() -> None:
    cols = [("ID", "NUMBER"), ("SEEN", "DATE")]
    tick = lambda n: [[1, "TS:2026-12-05 10:00:%02d" % n]]  # noqa: E731
    rec = _view(cols, tick, tick, rules=None, volatile=True)
    assert rec["verdict"] == UNDEFINED and rec["set_aside"]["columns"] == ["SEEN"]
    assert rec["definedness_probes"]["source"][0]["result"] == "changed"
    same = [[1, "TS:2026-12-05 00:00:00"]]
    rec = _view(cols, same, same, rules=None, volatile=True)  # a clock of whole days does not move
    assert rec["verdict"] == SAME and rec["definedness_probes"]["target"][0]["result"] == "same"
    assert "definedness_probes" not in _view(cols, same, same, rules=None, volatile=False)


# ---------------------------------------------------------------- item 3: functions

def _fp(rules: Rules | None) -> functions.FnPair:
    f = Function("APP", "F", [Param("P", "VARCHAR2")], "VARCHAR2")
    g = Function("app", "f", [Param("p", "varchar")], "varchar")
    fp = functions.FnPair("f", f, g)
    fp.rules = rules
    return fp


def _call(tid: str, s: Any, t: Any, outcome: str) -> dict:
    return {"tid": tid, "origin": "edge", "values": [tid], "source_sql": "s", "target_sql": "t",
            "source": {"kind": "value", "value": s, "type": "VARCHAR2"},
            "target": {"kind": "value", "value": t, "type": "varchar"}, "outcome": outcome}


def test_a_function_is_read_strictly_and_under_the_rules() -> None:
    calls = [_call("a", None, "", "differs"), _call("b", "x  ", "x", "differs"), _call("c", "y", "y", "same")]
    rec = functions.judge({"notes": []}, _fp(ALL), calls, [], 0.0)
    assert rec["verdict"] == NO_DIFFERENCE and rec["verdict_text"] == "NO DIFFERENCE IN 3 CALLS"
    assert rec["strict"]["verdict"] == DIFFERENT and rec["strict"]["reason"].startswith("2 of 3 calls differ")
    assert [c.get("agrees_under") for c in rec["calls"]] == [EMPTY, TRAILING, None]
    assert [c["outcome"] for c in rec["calls"]] == ["differs", "differs", "same"]  # the strict outcomes are kept
    assert rec["agree_only_under"] == {DIGITS: 0, TRAILING: 1, EMPTY: 1, SECONDS: 0}
    calls.append(_call("d", None, " ", "differs"))  # a blank against NULL: a difference whatever the rules
    rec = functions.judge({"notes": []}, _fp(ALL), calls, [], 0.0)
    assert rec["verdict"] == DIFFERENT and rec["reason"].startswith("1 of 4 calls differ")
    unstable = [{"tid": "a", "side": "source", "first": {}, "second": {}, "sql": "s"}]
    assert functions.judge({"notes": []}, _fp(ALL), calls, unstable, 0.0)["verdict"] == UNDEFINED


def test_without_rules_a_function_record_is_the_strict_one() -> None:
    rec = functions.judge({"notes": []}, _fp(None), [_call("a", None, "", "differs")], [], 0.0)
    assert rec["verdict"] == DIFFERENT and rec["strict"]["verdict"] == DIFFERENT and rec["agree_only_under"] == {}


# ---------------------------------------------------------------- items 2 and 4: scope and entries that no longer fit

def _obj(name: str, verdict: str, kind: str = "view", cols: list | None = None, strict: str | None = None) -> dict:
    o = {"kind": kind, "name": name, "verdict": verdict, "verdict_text": text(verdict, 3), "reason": "r",
         "source": name, "target": name}
    if cols is not None:
        o["evidence"] = {"differing_columns": cols}
    o["strict"] = {"verdict": strict or verdict, "verdict_text": text(strict or verdict, 3)}
    return o


def _acc(tmp_path: Any, entries: str, rules: str = "") -> acceptance.Acceptance:
    return acceptance.load(_write(tmp_path, rules + entries))


def _entry(obj: str, extra: str = "") -> str:
    return '[[accept]]\nobject = "%s"\nreason = "known"\nby = "dba"\n%s\n' % (obj, extra)


def test_scope_whole_object_and_named_columns(tmp_path: Any) -> None:
    res = {"objects": [_obj("v_a", DIFFERENT, cols=["X", "Y"]), _obj("v_b", DIFFERENT, cols=["X", "Y"]),
                       _obj("v_c", SHAPE, cols=["X"]), _obj("f_d", ERROR1, kind="function"),
                       _obj("v_e", DIFFERENT, cols=["x"])], "left_out": []}
    a = _acc(tmp_path, _entry("v_a") + _entry("V_B", 'columns = ["x"]') + _entry("v_c", 'columns = ["x"]') +
             _entry("f_d") + _entry("v_e", 'columns = ["X", "z"]'))
    acceptance.apply(a, res, dt.date(2026, 12, 5))
    acc = {o["name"]: bool(o.get("accepted")) for o in res["objects"]}
    assert acc == {"v_a": True, "v_b": False, "v_c": False, "f_d": True, "v_e": True}
    nf = {e["object"]: (e["kind"], e["detail"]) for e in res["no_longer_fit"]}
    assert nf["V_B"][0] == acceptance.OUTSIDE_SCOPE and "Y" in nf["V_B"][1]
    assert nf["v_c"][0] == acceptance.OUTSIDE_SCOPE and "SHAPE" in nf["v_c"][1]
    assert res["acceptance"]["applied"] == 3


def test_every_kind_of_entry_that_no_longer_fits(tmp_path: Any) -> None:
    res = {"objects": [_obj("v_fixed", SAME), _obj("v_rule", SAME, strict=DIFFERENT), _obj("v_old", DIFFERENT),
                       _obj("x", DIFFERENT), _obj("x", NO_DIFFERENCE, kind="function"), _obj("v_ok", DIFFERENT)],
           "left_out": [{"kind": "view", "name": "v_gone_t", "reason": "only on the source"},
                        {"kind": "function", "name": "f_writes", "reason": "changes data: source: INSERT"}],
           "not_selected": [{"kind": "view", "name": "v_skip", "why": "--only or --exclude"}]}
    a = _acc(tmp_path, _entry("v_fixed") + _entry("v_rule") + _entry("v_old", "until = 2026-12-04") +
             _entry("x") + _entry("v_gone") + _entry("v_gone_t") + _entry("f_writes") + _entry("v_skip") +
             _entry("v_ok", "until = 2026-12-05"))
    acceptance.apply(a, res, dt.date(2026, 12, 5))
    kinds = {e["object"]: e["kind"] for e in res["no_longer_fit"]}
    assert kinds == {"v_fixed": acceptance.NO_LONGER_DIFFERS, "v_rule": acceptance.NO_LONGER_DIFFERS,
                     "v_old": acceptance.LAPSED, "x": acceptance.AMBIGUOUS, "v_gone": acceptance.DOES_NOT_EXIST,
                     "v_gone_t": acceptance.DOES_NOT_EXIST, "f_writes": acceptance.LEFT_OUT}
    st = {e["object"]: e["status"] for e in res["acceptance"]["entries"]}
    assert st["v_skip"] == acceptance.NOT_RUN and st["v_ok"] == acceptance.APPLIED  # the last day still holds
    assert not any(o.get("accepted") for o in res["objects"] if o["name"] != "v_ok")
    assert "under the rules" in [e for e in res["no_longer_fit"] if e["object"] == "v_rule"][0]["detail"]


def _settings(**kw: Any) -> runner.Settings:
    return runner.Settings(**kw)


def _res(objs: list, **extra: Any) -> dict:
    res = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "2026-12-05 10:00:00 UTC",
           "finished": "2026-12-05 10:01:00 UTC", "settings": {"objects": ["views", "functions"]},
           "source": {"endpoint": "oracle://app@h:1521/S", "version": "Oracle 23"},
           "target": {"endpoint": "postgres://app@h:5432/d", "version": "PostgreSQL 17"},
           "rows": {"rows_held_identically": 12, "tables": [{"table": "t1", "status": "identical"},
                                                                {"table": "t2", "status": "rows differ"}]},
           "objects": objs, "left_out": [], "summary": {}, "rules_in_force": []}
    res.update(extra)
    return res


def test_accepted_objects_do_not_count_towards_the_exit_code(tmp_path: Any) -> None:
    a = _acc(tmp_path, _entry("v_a") + _entry("v_b"))
    res = _res([_obj("v_a", DIFFERENT, cols=["X"]), _obj("v_b", SHAPE)])
    signoff.finish(res, _settings(acceptance=a))
    assert res["exit_code"] == 0 and res["signoff"]["clean"] and res["summary"]["accepted"] == 2
    res = _res([_obj("v_a", DIFFERENT, cols=["X"]), _obj("v_b", SHAPE), _obj("v_c", UNDEFINED),
                _obj("f", DIFFERENT, kind="function")])
    signoff.finish(res, _settings(acceptance=a))
    assert res["exit_code"] == 1 and res["signoff"]["differences_not_accepted"] == 1
    assert res["signoff"]["not_accepted"] == [{"kind": "function", "name": "f", "verdict": DIFFERENT}]


# ---------------------------------------------------------------- item 5: since the last run

def _prev(tmp_path: Any, objs: list, name: str = "prev.json", **extra: Any) -> history.Previous:
    doc = _res(objs, **extra)
    p = os.path.join(str(tmp_path), name)
    json.dump(doc, open(p, "w"))
    return history.load(p)


def test_categories_of_an_object_compared_in_both_runs() -> None:
    c = lambda b, n: history.category(b, n)[0]  # noqa: E731
    d, s = _obj("v", DIFFERENT, cols=["X"]), _obj("v", SAME)
    assert c(s, d) == history.NEW and c(d, s) == history.FIXED and c(d, d) == history.UNCHANGED
    assert c(d, _obj("v", DIFFERENT, cols=["x", "Y"])) == history.CHANGED  # other columns
    assert c(d, _obj("v", DIFFERENT, cols=["x"])) == history.UNCHANGED  # case does not count
    assert c(d, _obj("v", SHAPE)) == history.CHANGED  # another verdict
    r = _obj("v", SAME, strict=DIFFERENT)
    assert c(s, r) == history.CHANGED and c(r, s) == history.CHANGED  # agreement under the rules gained or lost
    assert c(r, d) == history.NEW and c(d, r) == history.FIXED and c(r, r) == history.UNCHANGED
    u = _obj("v", UNDEFINED)
    assert c(u, u) == history.UNCHANGED and c(u, d) == history.CHANGED and c(d, u) == history.CHANGED
    assert c(s, u) == history.CHANGED and c(u, s) == history.CHANGED  # undefined is never NEW or FIXED
    k = _obj("v", CANNOT)
    assert c(k, d) == history.NEW and c(d, k) == history.CHANGED and c(k, s) == history.CHANGED
    f1, f2 = _obj("f", DIFFERENT, kind="function"), _obj("f", NO_DIFFERENCE, kind="function")
    assert c(f1, f2) == history.FIXED and c(f1, f1) == history.UNCHANGED


def test_since_the_last_run_lists_appeared_disappeared_and_not_run(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_obj("v_a", DIFFERENT, cols=["X"]), _obj("v_gone", SAME), _obj("v_left", SAME),
                            _obj("v_skip", DIFFERENT, cols=["X"]), _obj("f", DIFFERENT, kind="function")],
                 not_selected=[{"kind": "view", "name": "v_then_skipped", "why": "--recheck"}])
    now = _res([_obj("v_a", DIFFERENT, cols=["X", "Y"]), _obj("v_new", DIFFERENT, cols=["X"]),
                _obj("v_then_skipped", SAME), _obj("f", NO_DIFFERENCE, kind="function")],
               left_out=[{"kind": "view", "name": "v_left", "reason": "reads tables whose rows are not the same"}],
               not_selected=[{"kind": "view", "name": "v_skip", "why": "--recheck: in agreement"}])
    sl = history.compare(prev, now)
    cat = {r["name"]: r["category"] for r in sl["objects"]}
    assert cat == {"v_a": history.CHANGED, "v_gone": history.DISAPPEARED, "v_left": history.DISAPPEARED,
                   "v_skip": history.NOT_RUN_NOW, "f": history.FIXED, "v_new": history.APPEARED,
                   "v_then_skipped": history.NOT_RUN_BEFORE}
    assert "left out now: reads tables" in [r for r in sl["objects"] if r["name"] == "v_left"][0]["detail"]
    assert sl["counts"][history.CHANGED] == 1 and sl["counts"][history.APPEARED] == 1


def test_exit_on_new_counts_only_new_changed_and_appeared_differences(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_obj("v_old", DIFFERENT, cols=["X"]), _obj("v_kind", DIFFERENT, cols=["X"])])
    objs = [_obj("v_old", DIFFERENT, cols=["X"]), _obj("v_kind", DIFFERENT, cols=["X"])]
    res = _res(objs)
    signoff.finish(res, _settings(previous=prev, exit_on_new=True))
    assert res["exit_code"] == 0 and not res["signoff"]["clean"]  # nothing new; still not clean for sign-off
    res = _res([_obj("v_old", DIFFERENT, cols=["X"]), _obj("v_kind", SHAPE)])
    signoff.finish(res, _settings(previous=prev, exit_on_new=True))
    assert res["exit_code"] == 1
    a = acceptance.load(_write(tmp_path, _entry("v_kind")))
    res = _res([_obj("v_old", DIFFERENT, cols=["X"]), _obj("v_kind", SHAPE)])
    signoff.finish(res, _settings(previous=prev, exit_on_new=True, acceptance=a))
    assert res["exit_code"] == 0  # changed, but accepted
    res = _res([_obj("v_old", DIFFERENT, cols=["X"]), _obj("v_kind", DIFFERENT, cols=["X"]),
                _obj("v_new", DIFFERENT, cols=["X"])])
    signoff.finish(res, _settings(previous=prev, exit_on_new=True))
    assert res["exit_code"] == 1  # appeared and differs


def test_a_previous_report_that_cannot_be_used_is_refused(tmp_path: Any) -> None:
    for body, words in (("{", "is not JSON"), ('{"tool": {"name": "other"}}', "not a report.json written by"),
                        ('{"tool": {"name": "sqlverify"}, "plan_only": true}', "--plan-only"),
                        ('{"tool": {"name": "sqlverify"}}', "no list of objects"),
                        ('{"tool": {"name": "sqlverify"}, "objects": [{"name": "v", "kind": "view"}]}', "object 1")):
        p = _write(tmp_path, body, "r.json")
        with pytest.raises(history.HistoryError) as e:
            history.load(p)
        assert words in str(e.value)


def test_a_report_of_version_0_1_0_is_read(tmp_path: Any) -> None:
    """Before phase 2 a report had no strict reading, no rules and no list of objects not run."""
    old = {"tool": {"name": "sqlverify", "version": "0.1.0"}, "started": "x", "objects": [
        {"kind": "view", "name": "v", "verdict": DIFFERENT, "verdict_text": DIFFERENT, "reason": "",
         "evidence": {"differing_columns": ["A"]}},
        {"kind": "function", "name": "f", "verdict": NO_DIFFERENCE, "verdict_text": "NO DIFFERENCE IN 40 CALLS"}],
        "left_out": []}
    p = _write(tmp_path, json.dumps(old), "old.json")
    prev = history.load(p)
    sl = history.compare(prev, _res([_obj("v", DIFFERENT, cols=["a"]), _obj("f", NO_DIFFERENCE, kind="function")]))
    assert [r["category"] for r in sl["objects"]] == [history.UNCHANGED, history.UNCHANGED]
    assert any("earlier version" in n for n in sl["notes"])


# ---------------------------------------------------------------- item 6: recheck

def test_recheck_runs_only_the_objects_not_in_agreement(tmp_path: Any) -> None:
    prev = _prev(tmp_path, [_obj("v_d", DIFFERENT), _obj("v_s", SAME), _obj("v_u", UNDEFINED),
                            _obj("v_r", SAME, strict=DIFFERENT), _obj("f", CANNOT, kind="function")])
    assert [prev.to_recheck("view", n) for n in ("v_d", "V_S", "v_u", "v_r", "v_new")] == [
        True, False, True, False, False]
    assert prev.to_recheck("function", "f") and not prev.to_recheck("view", "f")
    s, res = _settings(recheck=prev), {}
    assert runner._chosen("view", "v_d", s, res) and not runner._chosen("view", "v_s", s, res)
    assert res["not_selected"] == [{"kind": "view", "name": "v_s",
                                    "why": "--recheck: in agreement (SAME ON 3) in the report rechecked"}]


def test_recheck_and_previous_options_are_checked_before_the_run(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(cli, "run", lambda *a: pytest.fail("the run must not start"))
    base = ["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d", "--out", str(tmp_path / "o")]
    assert cli.main(base + ["--exit-on-new"]) == 2
    assert cli.main(base + ["--recheck", str(tmp_path / "none.json")]) == 2
    p = _write(tmp_path, "{}", "r.json")
    assert cli.main(base + ["--previous", p]) == 2
    assert cli.main(base + ["--plan-only", "--write-acceptance", str(tmp_path / "n.toml")]) == 2
    t = _write(tmp_path, "", "exists.toml")
    assert cli.main(base + ["--write-acceptance", t]) == 2  # never overwritten


# ---------------------------------------------------------------- item 7: the start of an acceptance file

def test_the_template_holds_one_entry_per_difference_and_cannot_be_used_as_it_is(tmp_path: Any) -> None:
    a = _acc(tmp_path, _entry("v_kept", 'columns = ["X"]'), '[rules]\ntrailing_blanks = true\n')
    res = _res([_obj("v_kept", DIFFERENT, cols=["X"]), _obj('v_"q"', DIFFERENT, cols=["A", "B"]),
                _obj("v_shape", SHAPE), _obj("f", ERROR1, kind="function"), _obj("v_same", SAME),
                _obj("v_u", UNDEFINED)], settings={"objects": ["views", "functions"],
                                                   "acceptance": a.describe()})
    signoff.finish(res, _settings(acceptance=a))
    body = signoff.template(res, _settings(acceptance=a))
    doc = tomllib.loads(body)
    assert doc["rules"] == {"trailing_blanks": True}
    objs = [(e["object"], e.get("columns"), e["reason"]) for e in doc["accept"]]
    assert objs == [("v_kept", ["X"], "known"), ("f", None, ""), ('v_"q"', ["A", "B"], ""), ("v_shape", None, "")]
    p = _write(tmp_path, body, "template.toml")
    with pytest.raises(acceptance.AcceptanceError) as e:
        acceptance.load(p)
    assert 'entry 2 (object = "f") has an empty reason and an empty by' in str(e.value)
    assert "entry 4" in str(e.value) and "entry 1 " not in str(e.value)


# ---------------------------------------------------------------- item 8: the sign-off summary

def test_the_signoff_summary_is_first_and_records_what_an_audit_needs(tmp_path: Any) -> None:
    a = _acc(tmp_path, _entry("v_a"), "[rules]\nempty_string_as_null = true\n")
    m = os.path.join(str(tmp_path), "map.toml")
    with open(m, "w") as f:
        f.write('[views]\nV_A = "a_v"\n')
    from sqlverify import naming
    mp = naming.load(m)
    res = _res([_obj("v_a", DIFFERENT, cols=["X"]), _obj("v_r", SAME, strict=DIFFERENT)],
               settings={"objects": ["views", "functions"], "acceptance": a.describe()},
               rules_in_force=a.rules.describe(), summary={"compared": {}, "verdicts": {}, "differ": 1,
                                                           "same_with_type_change": 0, "left_out": {}})
    res["objects"][1]["agree_only_under"] = {EMPTY: 4}
    signoff.finish(res, _settings(acceptance=a, mapping=mp))
    so = res["signoff"]
    assert so["clean"] and so["accepted"] == 1 and so["agreeing_only_under_a_rule"] == 1
    assert so["value_pairs_agreeing_only_under"] == {EMPTY: 4}
    rec = so["record"]
    assert rec["acceptance_file"]["sha256"] == a.sha256
    assert rec["mapping_file"] == {"file": "map.toml", "sha256": hashlib.sha256(open(m, "rb").read()).hexdigest()}
    assert rec["rows_held_identically"] == 12 and rec["tables_held_identically"] == 1
    assert rec["source"]["endpoint"] == "oracle://app@h:1521/S" and rec["started"] and rec["finished"]
    md = report.markdown(res)
    assert md.index("## Sign-off summary") < md.index("| source engine |") < md.index("## Result")
    assert "**Clean for sign-off.**" in md and a.sha256 in md
    assert "password" not in json.dumps(res).lower()


def test_a_partial_run_is_never_clean_for_signoff(tmp_path: Any) -> None:
    res = _res([_obj("v", SAME)], not_selected=[{"kind": "view", "name": "w", "why": "--recheck: in agreement"}])
    signoff.finish(res, _settings())
    assert not res["signoff"]["clean"] and "not run (--recheck)" in res["signoff"]["why_not_clean"][0]
    res = _res([_obj("v", SAME)], settings={"objects": ["views"]})
    signoff.finish(res, _settings())
    assert not res["signoff"]["clean"]


# ---------------------------------------------------------------- item 9: repeatable

def test_the_objects_that_reach_a_clock_or_a_random_value_are_found_through_what_they_name() -> None:
    cat = Catalog(schemas=["app"])
    cat.units = {"f_now": "function f_now return date is begin return SYSDATE; end;",
                 "f_wrap": "function f_wrap return date is begin return f_now() + 1; end;",
                 "f_pure": "function f_pure(p number) return number is begin return p * 2; end;",
                 "f_lit": "function f_lit return varchar2 is begin return 'sysdate'; end;"}
    cat.views = {("app", "v_a"): View("app", "v_a", "select f_wrap() d from dual"),
                 ("app", "v_b"): View("app", "v_b", "select * from v_a"),
                 ("app", "v_c"): View("app", "v_c", "select f_pure(1) x from dual"),
                 ("app", "v_d"): View("app", "v_d", "select random() r"),
                 ("app", "v_e"): View("app", "v_e", "select current timestamp from sysibm.sysdummy1")}
    vs, us = clock.reaching(cat)
    assert vs == {("app", "v_a"), ("app", "v_b"), ("app", "v_d"), ("app", "v_e")}
    assert us == {"f_now", "f_wrap"}  # a literal 'sysdate' is no clock
    assert clock.function_reaches("return f_wrap() + 1", us, cat.units)
    assert not clock.function_reaches("return p + 1", us, cat.units)


class CallStub(Engine):
    """A side whose function returns the clock of whole seconds (read: the number of the call)."""

    def __init__(self, engine: str) -> None:
        super().__init__(None)
        self.engine = engine
        self.n = itertools.count()

    def call_sql(self, fn: Function, values: list) -> str:
        return "SELECT f(%d)" % len(values)

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        return Result([("F", "DATE")], [["TS:2026-12-05 10:00:%02d" % (next(self.n) // 4)]])


def test_a_function_that_reaches_a_clock_is_called_again_after_a_second(monkeypatch: Any) -> None:
    slept = []
    monkeypatch.setattr(functions.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(functions, "SECOND_PASS_GAP_S", 1.1)
    f = Function("APP", "F_NOW", [], "DATE")
    fp = functions.FnPair("f_now", f, Function("app", "f_now", [], "timestamp"))
    fp.volatile = True
    functions.run_calls(CallStub("oracle"), CallStub("postgres"), fp, [{"tid": "d0", "origin": "data",
                                                                       "values": []}], 5)
    assert slept == [1.1]
    fp.volatile = False
    slept.clear()
    functions.run_calls(CallStub("oracle"), CallStub("postgres"), fp, [{"tid": "d0", "origin": "data",
                                                                       "values": []}], 5)
    assert slept == []


def test_rows_left_over_are_matched_in_the_same_order_whatever_order_the_engine_returns() -> None:
    fams = [("exact", "exact"), ("text", "text")]
    src = [[i, "n%d  " % i] for i in range(30)] + [[99, "x"]]
    tgt = [[i, "n%d" % i] for i in range(30)] + [[99, "y"]]
    out = {json.dumps(tolerance.match_rows(src[::k], tgt[::-1], fams, ALL)[:2]) for k in (1, -1)}
    assert len(out) == 1


# ---------------------------------------------------------------- item 10: nothing else changes

def test_without_the_new_options_the_exit_code_and_summary_line_are_those_of_before(tmp_path: Any) -> None:
    objs = [_obj("v", DIFFERENT, cols=["X"]), _obj("w", UNDEFINED)]
    res = _res(objs, summary={"compared": {"view": 2}, "differ": 1, "differ_with_cause": 0, "undefined": 1,
                              "cannot_tell": 0})
    signoff.finish(res, _settings())
    assert res["exit_code"] == 1 and "accepted" not in res["summary"]
    assert "since_last_run" not in res and "acceptance" not in res and "no_longer_fit" not in res
    assert cli.summary_line(res, "out") == ("sqlverify: 2 views compared; 1 differ (0 with a named cause); 1 undefined "
                                            "on this data, 0 cannot tell; 0 left out; exit code 1; reports in out")
    md = report.markdown(dict(res, summary=dict(res["summary"], verdicts={}, same_with_type_change=0, left_out={})))
    assert "## Objects that differ (1)" in md and "Accepted differences" not in md and "Since the last run" not in md
    assert "tolerance rules in force | none" in md


def test_settings_without_new_options_carry_no_rules() -> None:
    s = runner.Settings()
    assert s.rules is None and s.acceptance is None and s.previous is None and s.recheck is None


# ---------------------------------------------------------------- 0.4.1: a run that compared nothing

@pytest.mark.parametrize("extra,why", [
    ({"left_out": [{"kind": "view", "name": "v", "reason": "only on the source"}]}, "1 objects were left out and 0"),
    ({"not_selected": [{"kind": "view", "name": "v", "why": "--only: x"}]}, "0 objects were left out and 1"),
    ({"rows": {"tables": []}}, "no view, no routine and no table with the same rows was found"),
    ({"rows": {"tables": [{"table": "t", "status": "rows differ"}]}}, "no table with the same rows was found"),
])
def test_a_run_that_compared_nothing_is_not_clean_and_ends_with_2(extra: dict, why: str) -> None:
    res = _res([], **extra)
    signoff.finish(res, _settings())
    assert res["exit_code"] == 2 and why in res["exit_code_meaning"]
    assert res["signoff"]["clean"] is False and why in res["signoff"]["why_not_clean"][0]


def test_tables_alone_held_identically_are_something_compared() -> None:
    res = _res([], rows={"rows_held_identically": 3, "tables": [{"table": "t", "status": "identical"}]})
    signoff.finish(res, _settings())
    assert res["exit_code"] == 0 and res["signoff"]["clean"] is True


def _nothing(res: dict, why: str) -> None:
    signoff.finish(res, _settings())
    assert res["exit_code"] == 2 and why in res["exit_code_meaning"]
    assert res["signoff"]["clean"] is False and why in res["signoff"]["why_not_clean"][0]


def test_empty_tables_alone_are_nothing_compared() -> None:
    _nothing(_res([], rows={"rows_held_identically": 0, "tables": [{"table": "t", "status": "identical"}]}),
             "the 1 tables that are the same on both sides hold no row")


def test_objects_that_cannot_be_told_are_nothing_compared_and_one_that_can_is() -> None:
    rows = {"rows_held_identically": 3, "tables": [{"table": "t", "status": "identical"}]}
    _nothing(_res([_obj("v", CANNOT)], rows=rows), "1 objects were run, and of none could it be told")
    res = _res([_obj("v", CANNOT), _obj("w", SAME)], rows=rows)
    signoff.finish(res, _settings())
    assert res["exit_code"] == 0 and res["signoff"]["clean"] is True


def test_a_recheck_with_nothing_left_is_no_failure_and_not_clean() -> None:
    res = _res([])
    res["not_selected"] = [{"kind": "view", "name": "v", "why": "--recheck: SAME in the report rechecked"}]
    signoff.finish(res, _settings())
    assert res["exit_code"] == 0 and res["exit_code_meaning"].startswith("nothing is left to recheck")
    assert res["signoff"]["clean"] is False and "1 objects paired on both sides were not run" in \
        res["signoff"]["why_not_clean"][0]
    res = _res([])  # the same without --recheck: nothing was compared
    res["not_selected"] = [{"kind": "view", "name": "v", "why": "--only or --exclude"}]
    _nothing(res, "0 objects were left out and 1 were not run")


# ---------------------------------------------------------------- 0.4.2: tables whose every statement was refused; the code accepted

def _refused(name: str, signed: str, message: str = "ORA-20001: no such user") -> dict:
    return dict(_obj(name, CANNOT, "trigger"), every_statement_failed=3, refused_with=message, signed=signed,
                reason="every statement failed on both sides; the commonest error on the source (3 of 3 statements): " + message)


def test_tables_whose_every_statement_was_refused_are_one_line_and_each_can_be_accepted(tmp_path: Any) -> None:
    objs = [_obj("v", NO_DIFFERENCE)] + [_refused("t%d:insert" % i, "%016x" % i, *(["other"] if i == 2 else [])) for i in range(3)]
    res, s = _res(copy.deepcopy(objs)), runner.Settings()
    signoff.finish(res, s)
    assert res["exit_code"] == 0 and not res["signoff"]["clean"]
    assert len(res["signoff"]["why_not_clean"]) == 1 and res["signoff"]["why_not_clean"][0].startswith("3 tables and events: every ")
    assert "most often: ORA-20001: no such user (2)" in res["signoff"]["why_not_clean"][0]
    text_ = signoff.template(res, s)
    assert text_.count('cannot_tell = "every statement failed on both sides"') == 3 and 'fingerprint = "0000000000000002"' in text_
    signed = text_.replace('reason = ""', 'reason = "checked by hand"').replace('by = ""', 'by = "me"')
    s = runner.Settings(acceptance=acceptance.load(_write(tmp_path, signed)))
    res = _res(copy.deepcopy(objs))
    signoff.finish(res, s)
    assert res["signoff"]["clean"] and res["no_longer_fit"] == [] and res["signoff"]["accepted"] == 3
    assert res["summary"]["differ_not_accepted"] == 0 and "cannot_tell" in signoff.template(res, s)
    changed = copy.deepcopy(objs)
    changed[1]["signed"] = "f" * 16  # a trigger of the table is another now
    changed[2].update(verdict=NO_DIFFERENCE, verdict_text="NO DIFFERENCE", reason="")
    del changed[2]["every_statement_failed"]
    changed[3]["reason"] = "every read was cut"
    res = _res(changed)
    signoff.finish(res, s)
    assert [x["kind"] for x in res["no_longer_fit"]] == [acceptance.OTHER_TEXTS, acceptance.NOW_DECIDED, acceptance.OTHER_CANNOT]
    assert 'write fingerprint = "ffffffffffffffff" into the entry' in res["no_longer_fit"][0]["detail"] and not res["signoff"]["clean"]


def test_an_entry_with_a_fingerprint_is_for_that_code_and_one_without_goes_on_and_is_named(tmp_path: Any) -> None:
    entry = '[[accept]]\nobject = "f"\nkind = "function"\n%sreason = "r"\nby = "b"\n'
    for mark, now, fits, told in (("", "a" * 16, True, True), ("a" * 16, "a" * 16, True, False), ("b" * 16, "a" * 16, False, False)):
        s = runner.Settings(acceptance=acceptance.load(_write(tmp_path, entry % ('fingerprint = "%s"\n' % mark if mark else ""))))
        res = _res([dict(_obj("f", DIFFERENT, "function"), signed=now)])
        signoff.finish(res, s)
        assert (res["exit_code"] == 0) is fits and bool(signoff.no_code(res)) is told, mark
        assert ("1 entry of the acceptance file holds no fingerprint" in "\n".join(report._signoff(res))) is told
        assert 'fingerprint = "%s"' % (mark or now) in signoff.template(res, s)


@pytest.mark.parametrize("more", ['fingerprint = "xyz"\n', 'fingerprint = 7\n', 'cannot_tell = "every"\nkind = "function"\n', 'cannot_tell = ""\nkind = "trigger"\n'])
def test_a_fingerprint_or_cannot_tell_that_cannot_be_used_stops_the_run(tmp_path: Any, more: str) -> None:
    with pytest.raises(acceptance.AcceptanceError, match="fingerprint is|cannot_tell is"):
        _acc(tmp_path, '[[accept]]\nobject = "f"\nreason = "r"\nby = "b"\n' + more)


def test_the_mark_of_an_objects_code_follows_every_part_of_it() -> None:
    from sqlverify import fingerprint
    from sqlverify.engines.base import Catalog, Function, Package, Trigger, View

    def cat(**to: Any) -> Catalog:
        c = Catalog(schemas=["app"])
        c.functions = [Function("app", "f", [], "int", "SELECT helper(1)", header=to.get("header", "s f")), Function("app", "helper", [], "int", to.get(
            "helper", "1")), Function("app", "tf", [], "trigger", to.get("tf", "x")), Function("app", "other", [], "int", to.get("other", "1"))]
        c.views = {("app", "v"): View("app", "v", to.get("view", "SELECT 1"))}
        c.packages = {("app", "p"): Package("app", "p", "SPEC", to.get("body", "BODY"))}
        c.triggers = [Trigger("app", "tr", ("app", "t"), "BEFORE", "INSERT", "ROW", to.get("on", True), "x", "tf", when=to.get("when", ""))]
        return c

    def marks(**to: Any) -> dict:
        objs = [dict(_obj(n, DIFFERENT, k), source=s, target=s) for n, k, s in (
            ("f", "function", "app.f"), ("v", "view", "app.v"), ("p.g", "function", "app.p.g"), ("t:insert", "trigger", "app.t"))]
        fingerprint.sign(objs, (cat(),), (cat(**to),))
        return {o["name"]: o["signed"] for o in objs}
    base = marks()
    assert all(re.fullmatch("[0-9a-f]{16}", x) for x in base.values()) and base == marks()
    for to, which in ((dict(header="v f"), ["f"]), (dict(helper="2"), ["f"]), (dict(view="SELECT 2"), ["v"]), (dict(body="B2"), ["p.g"]),
                      (dict(tf="y"), ["t:insert"]), (dict(on=False), ["t:insert"]), (dict(when="new.a > 1"), ["t:insert"]), (dict(other="2"), [])):
        now = marks(**to)
        assert [n for n in base if base[n] != now[n]] == which, to
    same = [_obj("f", NO_DIFFERENCE, "function")]
    fingerprint.sign(same, (cat(),), (cat(),))
    assert "signed" not in same[0]


def test_a_row_policy_on_the_source_is_said_and_the_run_is_not_clean() -> None:
    res = _res([_obj("v", NO_DIFFERENCE)], row_policies=["APP.T (APP.PF)"])
    signoff.finish(res, runner.Settings())
    assert res["exit_code"] == 0 and not res["signoff"]["clean"] and "row policy" in res["signoff"]["why_not_clean"][0]
    assert "APP.T (APP.PF)" in "\n".join(report._signoff(res))


def test_an_acceptance_file_written_by_this_version_is_read_again() -> None:
    a = acceptance.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "acceptance_0_4_2.toml"))
    assert [(e.object, e.kind) for e in a.entries] == [("net", "function"), ("orders:insert", "trigger"), ("orders:update", "trigger"), ("order_net", "view")]


@pytest.mark.parametrize("name", ["plain_v", "my view", "open-orders", "Mixed", "straße", "a.b", 'say "x"', "f(x)", "a:b"])
def test_the_mark_of_a_view_is_found_whatever_its_name_and_follows_its_options(name: str) -> None:
    from sqlverify import fingerprint

    def cat(text: str = "SELECT 1", options: str = "", helper: str = "SELECT 2") -> Catalog:
        c = Catalog(schemas=["app"])
        c.views = {("app", n.lower()): View("app", n, t, options=o) for n, t, o in (
            (name, text, options), ("over", 'SELECT * FROM app."%s"' % name.replace('"', '""'), ""), ("the other", helper, ""))}
        return c
    for shown in (name, "app." + name, 'app."%s"' % name):
        for obj in (shown, "app.over"):  # and a view that reads it
            seen = []
            for c in (cat(), cat(), cat(helper="SELECT 3"), cat("SELECT 4"), cat(options="security_invoker=true")):
                o = dict(_obj("x", DIFFERENT), source=obj, target=obj)
                fingerprint.sign([o], (cat(),), (c,))
                seen.append(o["signed"])
            assert seen[0] == seen[1] == seen[2] and len(set(seen)) == 3, (shown, obj, seen)


def test_an_entry_whose_code_was_not_found_is_counted_and_named(tmp_path: Any) -> None:
    s = runner.Settings(acceptance=_acc(tmp_path, '[[accept]]\nobject = "f"\nkind = "function"\nreason = "r"\nby = "b"\n'))
    res = _res([_obj("f", DIFFERENT, "function")])
    signoff.finish(res, s)
    assert res["exit_code"] == 0 and "but not for f, whose code was not found" in signoff.no_code(res) and "1 entry" in signoff.no_code(res)


def test_policies_that_the_account_cannot_see_are_one_line_and_change_nothing() -> None:
    res = _res([_obj("v", NO_DIFFERENCE)], policies_unseen="SELECT 1 FROM sys.dba_audit_policies")
    signoff.finish(res, runner.Settings())
    text_ = "\n".join(report._signoff(res))
    assert res["exit_code"] == 0 and res["signoff"]["clean"] and text_.count("cannot see the audit policies") == 1 and "dba_audit_policies" in text_
