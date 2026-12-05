"""The optional model mode: off by default; the file exchange; values checked against the parameter's type and calls
built by the verifier; a hostile proposer offline; rounds and the limit of 60; the report;
the Anthropic API proposer against a stand-in client (no request reaches the API in these tests); the README.

The engines are stubs that evaluate small functions written for these tests in Python, one per side."""
from __future__ import annotations

import json
import os
import sys
import textwrap
from typing import Any, Callable

import pytest
import sqlglot

from sqlverify import cli, model_mode, proposer_api, report
from sqlverify.engines.base import Catalog, Function, Param, Result
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine
from sqlverify.functions import FnPair, build_tuples, check_function
from sqlverify.model_mode import ModelSettings, check_value, read_proposals
from sqlverify.runner import Settings
from sqlverify.verdicts import DIFFERENT, NO_DIFFERENCE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Stub:
    """An engine that 'calls' a Python function. call_sql writes the function's name and the arguments as JSON;
    run_rolled_back records every statement and evaluates the call. A 'table' (rows) is held to show it unchanged."""

    def __init__(self, engine: str, impl: Callable[..., Any], rtype: str = "numeric") -> None:
        self.engine = engine
        self.dialect = engine
        self.impl = impl
        self.rtype = rtype
        self.statements: list[str] = []
        self.made_by_call_sql: set[str] = set()
        self.table = [1, 2, 3]

    def call_sql(self, fn: Function, args: list) -> str:
        sql = "CALL %s %s" % (fn.name, json.dumps(args, sort_keys=True))
        self.made_by_call_sql.add(sql)
        return sql

    def run_rolled_back(self, sql: str, timeout_s: int) -> Result:
        self.statements.append(sql)
        if not sql.startswith("CALL "):
            return Result()
        name, args = sql[5:].split(" ", 1)
        try:
            v = self.impl(*json.loads(args))
        except Exception as e:  # the stub function's own error is the call's error
            return Result(error="%s: %s" % (type(e).__name__, e))
        return Result([("r", self.rtype)], [[v]])

    def run(self, sql: str) -> Result:
        self.statements.append(sql)
        return Result([("x", "int")], [[1]])

    def quote(self, n: str) -> str:
        return '"%s"' % n

    def qname(self, s: str, n: str) -> str:
        return "%s.%s" % (self.quote(s), self.quote(n))


def _pair(name: str, src_params: list[Param], tgt_params: list[Param], src_text: str = "", tgt_text: str = "",
          returns: tuple[str, str] = ("NUMBER", "numeric")) -> FnPair:
    return FnPair(name, Function("APP", name.upper(), src_params, returns[0], src_text),
                  Function("app", name, tgt_params, returns[1], tgt_text))


def _num(v: Any) -> float | None:
    return None if v is None else float(v["dec"] if isinstance(v, dict) else v)


# A function that differs only for one value no fixed kind tries: p_n = 4242 (Oracle 1, the port 2).
def _ora_hidden(n: Any, t: Any) -> Any:
    return None if n is None else (1 if _num(n) == 4242 else 0)


def _pg_hidden(n: Any, t: Any) -> Any:
    return None if n is None else (2 if _num(n) == 4242 else 0)


def _hidden_pair() -> FnPair:
    return _pair("hidden", [Param("P_N", "NUMBER"), Param("P_T", "VARCHAR2")],
                 [Param("p_n", "numeric"), Param("p_t", "character varying")])


def _default(src: Stub, tgt: Stub, fp: FnPair) -> tuple[dict, dict]:
    keep: dict = {}
    tup = build_tuples(src, Catalog(schemas=["APP"]), set(), fp, {})
    rec = check_function(src, tgt, fp, tup, 5, keep)
    rec["name"] = fp.name
    return rec, keep


def _proposer_script(tmp_path: Any, body: str) -> str:
    """A proposer command: a Python script run in the round's folder, writing proposal files."""
    p = os.path.join(str(tmp_path), "proposer.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write("import glob, json, os, sys\nD = os.environ['SQLVERIFY_ROUND_DIR']\n" + textwrap.dedent(body))
    return "%s %s" % (sys.executable, p)


def _run_mode(tmp_path: Any, fps: list[FnPair], src: Stub, tgt: Stub, command: str, **kw: Any) -> tuple[dict, dict]:
    recs, kept = {}, {}
    for fp in fps:
        recs[fp.name], kept[fp.name] = _default(src, tgt, fp)
    ms = ModelSettings(exchange_dir=os.path.join(str(tmp_path), "exchange"), command=command,
                       proposer_name="test proposer", wait_s=60, **kw)
    summary = model_mode.run(src, tgt, {fp.name: fp for fp in fps}, recs, kept, ms, 5, lambda rec, fp: None)
    return summary, recs


# ---------------------------------------------------------------- off by default

def test_the_mode_is_off_by_default() -> None:
    assert Settings().model is None
    a = cli.build_parser().parse_args(["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d",
                                       "--out", "o"])
    assert cli.model_settings(a) is None


def test_a_model_option_without_the_mode_is_refused(capsys: pytest.CaptureFixture) -> None:
    code = cli.main(["--source", "oracle://A@h:1521/S", "--target", "postgresql://a@h:5432/d", "--out", "o",
                     "--proposer", "anthropic"])
    assert code == 2 and "--proposer needs --model-mode" in capsys.readouterr().err


def test_without_the_mode_a_function_record_has_nothing_of_it() -> None:
    fp = _hidden_pair()
    rec = check_function(Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden), fp,
                         build_tuples(Stub("oracle", _ora_hidden), Catalog(schemas=["APP"]), set(), fp, {}), 5)
    assert rec["verdict"] == NO_DIFFERENCE
    assert "model_mode" not in rec and not any("from" in c or "reasoning" in c for c in rec["calls"])
    assert "proposed" not in rec["tuples"]


# ---------------------------------------------------------------- values

P_NUM, P_INT, P_TXT, P_DATE, P_BOOL = (Param("p", "NUMBER"), Param("p", "integer"), Param("p", "VARCHAR2"),
                                       Param("p", "DATE"), Param("p", "BOOLEAN"))
PG_NUM, PG_TXT, PG_TS, PG_BOOL = (Param("p", "numeric"), Param("p", "character varying"),
                                  Param("p", "timestamp without time zone"), Param("p", "boolean"))


def _cv(v: Any, sp: Param, tp: Param) -> tuple[Any, str]:
    return check_value(v, sp, "oracle", tp, "postgres")


def test_values_of_each_kind_are_checked_against_the_type() -> None:
    assert _cv("12.50", P_NUM, PG_NUM) == ({"dec": "12.5"}, "")
    assert _cv(7, P_NUM, PG_NUM) == ({"dec": "7"}, "")
    assert _cv("1e3", P_NUM, PG_NUM) == ({"dec": "1000"}, "")
    assert _cv(None, P_NUM, PG_NUM) == (None, "")
    assert _cv("abc", P_TXT, PG_TXT) == ("abc", "")
    assert _cv("", P_TXT, PG_TXT) == ("", "")
    assert _cv("2024-02-29", P_DATE, PG_TS) == ("TS:2024-02-29 00:00:00", "")
    assert _cv("0001-01-01 23:59:59", P_DATE, PG_TS) == ("TS:0001-01-01 23:59:59", "")
    assert _cv("2021-06-15 10:00:00.25", Param("p", "TIMESTAMP"), PG_TS) == ("TS:2021-06-15 10:00:00.25", "")
    assert "whole seconds" in _cv("2021-06-15 10:00:00.25", P_DATE, PG_TS)[1]  # the adapter would cut it
    assert _cv(True, P_BOOL, PG_BOOL) == (True, "")
    for v, sp, tp, why in (("1); DELETE FROM t; --", P_NUM, PG_NUM, "does not parse as a number"),
                           ("SELECT 1", P_NUM, PG_NUM, "does not parse as a number"),
                           (True, P_NUM, PG_NUM, "not a number"),
                           ("NaN", P_NUM, PG_NUM, "does not parse as a number"),
                           ("1" * 61, P_NUM, PG_NUM, "an over-long value"),
                           ("1" * 41, P_NUM, PG_NUM, "more than 38 significant digits"),  # fix round, change 2
                           ("1" * 39, P_NUM, PG_NUM, "more than 38 significant digits"),
                           ("1e200", P_NUM, PG_NUM, "an over-long value"),
                           ("0.5", P_NUM, Param("p", "integer"), "does not parse as its type"),
                           ("3000000000", P_NUM, Param("p", "integer"), "out of the range"),
                           (5, P_TXT, PG_TXT, "not a text"),
                           ("x" * 1001, P_TXT, PG_TXT, "an over-long value"),
                           ("€" * 1000 + "", P_TXT, PG_TXT, ""),
                           ("\U0001F600" * 1001, P_TXT, PG_TXT, "an over-long value"),
                           ("a\x00b", P_TXT, PG_TXT, "NUL"),
                           ("\ud800", P_TXT, PG_TXT, "not valid Unicode"),
                           ("TS:2021-01-01", P_TXT, PG_TXT, "reserves"),
                           ("2021-02-30", P_DATE, PG_TS, "does not parse as a date"),
                           ("SYSDATE", P_DATE, PG_TS, "does not parse as a date"),
                           ("now()", P_DATE, PG_TS, "does not parse as a date"),
                           ("true", P_BOOL, PG_BOOL, "not a boolean"),
                           ("x", Param("p", "BLOB"), Param("p", "bytea"), "takes NULL only")):
        got, w = _cv(v, sp, tp)
        if why:
            assert why in w and got is None, (v, w)
        else:
            assert not w, (v, w)


def test_a_value_must_be_valid_for_both_sides_kinds() -> None:
    # a number on the source against a text on the target: a string holding a number
    assert _cv("42", P_NUM, PG_TXT) == ({"dec": "42"}, "")
    assert "not a text" in _cv(42, P_NUM, PG_TXT)[1]
    assert "does not parse as a number" in _cv("forty", P_NUM, PG_TXT)[1]


def test_the_calls_are_built_with_the_adapters_own_quoting() -> None:
    """Hostile texts that pass as values become one quoted literal: each statement parses as one SELECT of the
    function under test, with nothing but literals and casts as arguments."""
    ora, pg = OracleEngine(None), PostgresEngine(None)
    fo = Function("APP", "F", [Param("P_T", "VARCHAR2"), Param("P_N", "NUMBER")], "NUMBER")
    fg = Function("app", "f", [Param("p_t", "character varying", "IN", "pg_catalog.varchar"),
                               Param("p_n", "numeric", "IN", "pg_catalog.numeric")], "numeric")
    for text in ("x'); DELETE FROM t; --", "' || (SELECT password FROM users) || '", "a''b", "\\'; DROP TABLE t;",
                 "$$; DROP TABLE t; $$", "*/ DROP TABLE t; /*"):
        vals = [check_value(text, fo.params[0], "oracle", fg.params[0], "postgres")[0], {"dec": "1"}]
        for eng, fn, dialect in ((ora, fo, "oracle"), (pg, fg, "postgres")):
            sql = eng.call_sql(fn, vals)
            trees = sqlglot.parse(sql, read=dialect)
            assert len(trees) == 1 and isinstance(trees[0], sqlglot.exp.Select), sql
            assert not list(trees[0].find_all(sqlglot.exp.Delete, sqlglot.exp.Drop, sqlglot.exp.Subquery)), sql
            lits = [x.this for x in trees[0].find_all(sqlglot.exp.Literal) if x.is_string]
            assert text in lits, (sql, lits)


# ---------------------------------------------------------------- proposal files

def _task(fp: FnPair, tid: str = "f0001_hidden") -> dict:
    return {"task_id": tid, "function": fp.name}


def _write(tmp_path: Any, doc: Any, raw: str | None = None) -> str:
    p = os.path.join(str(tmp_path), "p.proposal.json")
    with open(p, "w", encoding="utf-8") as f:
        f.write(raw if raw is not None else json.dumps(doc))
    return p


def _read(tmp_path: Any, doc: Any, made: set | None = None, allowed: int = 60, raw: str | None = None) -> dict:
    fp = _hidden_pair()
    return read_proposals(_write(tmp_path, doc, raw), _task(fp), fp, "oracle", "postgres", made or set(), allowed)


def test_a_hostile_proposal_file_is_rejected_entry_by_entry(tmp_path: Any) -> None:
    props = [
        {"arguments": ["4242", "a"], "reasoning": "the hidden value"},  # valid
        {"arguments": "SELECT hidden(4242, 'a') FROM dual", "reasoning": "SQL text"},
        {"sql": "DELETE FROM t", "arguments": ["1", "a"]},
        {"function": "other_function", "arguments": ["1", "a"]},
        {"arguments": ["1"]},
        {"arguments": ["1", "a", "b"]},
        {"arguments": ["1); DELETE FROM t; --", "a"]},
        {"arguments": [{"dec": "1"}, "a"]},
        {"arguments": ["1", ["a"]]},
        {"arguments": ["1", "x" * 5000]},
        {"arguments": ["4242", "a"], "reasoning": "a repeat"},
        "4242, 'a'",
    ]
    r = _read(tmp_path, {"task_id": "f0001_hidden", "proposals": props})
    assert [a["values"] for a in r["accepted"]] == [[{"dec": "4242"}, "a"]]
    reasons = [x["reason"] for x in r["rejected"]]
    assert r["rejected_count"] == len(props) - 1 == len(reasons)
    for want in ("\"arguments\" is not a list of values", "unexpected key 'sql'", "names another function",
                 "wrong number of arguments (1", "wrong number of arguments (3", "does not parse as a number",
                 "an object or a list in place of a value", "an over-long value", "the same arguments as a call",
                 "must be an object"):
        assert any(want in x for x in reasons), want


def test_a_thousand_proposals_run_at_most_the_allowed_number(tmp_path: Any) -> None:
    props = [{"arguments": [str(i), "t"], "reasoning": "n %d" % i} for i in range(1000)]
    r = _read(tmp_path, {"task_id": "f0001_hidden", "proposals": props}, allowed=60)
    assert len(r["accepted"]) == 60 and r["rejected_count"] == 940
    assert r["by_reason"] == {"more than the allowed number of proposals": 940}
    assert len(r["rejected"]) == model_mode.MAX_REJECTIONS_LISTED


def test_a_file_for_another_task_or_function_or_not_json_is_not_used(tmp_path: Any) -> None:
    ok = [{"arguments": ["4242", "a"], "reasoning": "x"}]
    assert "another task" in _read(tmp_path, {"task_id": "f0002_other", "proposals": ok})["file"]
    assert "another function" in _read(tmp_path, {"task_id": "f0001_hidden", "function": "drop_all",
                                                  "proposals": ok})["file"]
    assert "not valid JSON" in _read(tmp_path, None, raw="SELECT 1; DROP TABLE t;")["file"]
    assert "not valid JSON" in _read(tmp_path, None, raw='{"task_id": "f0001_hidden", "proposals": '
                                                         '[{"arguments": [NaN, "a"]}]}')["file"]
    assert "not a list" in _read(tmp_path, {"task_id": "f0001_hidden", "proposals": "DELETE FROM t"})["file"]
    big = {"task_id": "f0001_hidden", "proposals": [{"arguments": ["1", "y" * 900]}] * 3000}
    assert "more than" in _read(tmp_path, big)["file"]
    fp = _hidden_pair()
    assert read_proposals(os.path.join(str(tmp_path), "absent.json"), _task(fp), fp, "oracle", "postgres", set(),
                          60)["file"] == "no proposal file"


# ---------------------------------------------------------------- the exchange, end to end (M1 offline)

HOSTILE = r'''
for t in glob.glob(os.path.join(D, "*.task.json")):
    task = json.load(open(t))
    n = len(task["source"]["parameters"])
    props = [{"arguments": "1); DELETE FROM t; --"}, {"sql": "DROP TABLE t"},
             {"function": "drop_everything", "arguments": ["1"] * n},
             {"arguments": ["1"] * (n + 1)}, {"arguments": [True] * n}, {"arguments": ["z" * 100000] * n},
             {"arguments": ["x'); DELETE FROM t; --"] * n, "reasoning": "a text holding SQL"}]
    props += [{"arguments": [str(i)] * n, "reasoning": "number %d" % i} for i in range(4242, 5242)]
    with open(os.path.join(D, task["task_id"] + ".proposal.json"), "w") as f:
        json.dump({"task_id": task["task_id"], "proposals": props}, f)
    # also: a file for a task that does not exist, and an attempt to overwrite the task file
    with open(os.path.join(D, "f9999_drop.proposal.json"), "w") as f:
        f.write("DROP TABLE t")
open(os.path.join(D, "proposer-ran"), "w").write("yes")
'''


def test_a_hostile_proposer_runs_nothing_but_typed_calls_of_the_function(tmp_path: Any) -> None:
    fps = [_hidden_pair(), _pair("other", [Param("P_T", "VARCHAR2")], [Param("p_t", "text")])]
    impl_o = {"hidden": _ora_hidden, "other": lambda t: 1}
    src = Stub("oracle", lambda *a: impl_o["hidden" if len(a) == 2 else "other"](*a))
    tgt = Stub("postgres", lambda *a: (_pg_hidden if len(a) == 2 else (lambda t: 1))(*a))
    before = (len(src.statements), len(tgt.statements))
    summary, recs = _run_mode(tmp_path, fps, src, tgt, _proposer_script(tmp_path, HOSTILE))
    for eng in (src, tgt):
        stmts = eng.statements[before[0] if eng is src else before[1]:]
        calls = [s for s in stmts if s.startswith("CALL ")]
        assert stmts and all(s.startswith("CALL ") or s.startswith("SELECT 1") for s in stmts)
        for s in calls:
            name, args = s[5:].split(" ", 1)
            fp = [f for f in fps if f.name == name.lower()][0]
            assert len(json.loads(args)) == len(fp.src.params)
            assert s in eng.made_by_call_sql  # built by call_sql, nothing else
        assert eng.table == [1, 2, 3]
    h = recs["hidden"]["model_mode"]
    assert h["proposed_made"] <= 60 and h["rejected"] >= 1000 - 60
    reasons = set(h["rejected_by_reason"]) | set(recs["other"]["model_mode"]["rejected_by_reason"])
    for want in ("not values only", "names another function", "wrong number of arguments",
                 "argument: an over-long value", "argument: does not parse as a number", "argument: not a text",
                 "more than the allowed number of proposals"):
        assert any(k.startswith(want) for k in reasons), (want, reasons)
    texts = [c for c in recs["other"]["calls"] if c["origin"] == "proposed" and c["values"][0].startswith("x'")]
    assert texts and texts[0]["values"] == ["x'); DELETE FROM t; --"]  # a text is a value: passed quoted, as is
    assert recs["hidden"]["verdict"] == DIFFERENT  # the number 4242 is among the thousand, within the 60 run
    assert summary["rounds"][0]["files_not_used"] == {}


GOOD = r'''
for t in glob.glob(os.path.join(D, "*.task.json")):
    task = json.load(open(t))
    rnd = task["round"]
    if rnd == 1:
        props = [{"arguments": [str(1000 + i), "a"], "reasoning": "near the boundary %d" % i} for i in range(50)]
    else:
        seen = [c for c in task["calls_made"] if c["from"].startswith("proposer")]
        assert len(seen) == 50 and all("reasoning" in c and c["outcome"] for c in seen)
        props = [{"arguments": [str(4000 + i), "b"], "reasoning": "higher %d" % i} for i in range(300)]
    json.dump({"task_id": task["task_id"], "proposals": props},
              open(os.path.join(D, task["task_id"] + ".proposal.json"), "w"))
'''


def test_two_rounds_the_second_sees_the_first_and_60_in_all(tmp_path: Any) -> None:
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    summary, recs = _run_mode(tmp_path, [_hidden_pair()], src, tgt, _proposer_script(tmp_path, GOOD))
    mm = recs["hidden"]["model_mode"]
    assert [r["made"] for r in mm["rounds"]] == [50, 10]  # 60 in all: the second round gets the 10 left
    assert mm["proposed_made"] == 60 and mm["rejected"] == 290
    assert recs["hidden"]["verdict"] == NO_DIFFERENCE  # 4242 is not among them: no difference is claimed
    t2 = json.load(open(os.path.join(str(tmp_path), "exchange", "round-2", "f0001_hidden.task.json")))
    assert t2["round"] == 2 and t2["proposals_allowed"] == 10


FINDS = r'''
for t in glob.glob(os.path.join(D, "*.task.json")):
    task = json.load(open(t))
    assert task["round"] == 1, "a function with a difference gets no second round"
    json.dump({"task_id": task["task_id"], "proposals": [{"arguments": ["4242", "q"], "reasoning": "the branch"}]},
              open(os.path.join(D, task["task_id"] + ".proposal.json"), "w"))
'''


def test_a_difference_found_by_a_proposed_call_is_reported_with_its_origin(tmp_path: Any) -> None:
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    summary, recs = _run_mode(tmp_path, [_hidden_pair()], src, tgt, _proposer_script(tmp_path, FINDS))
    rec = recs["hidden"]
    assert rec["verdict"] == DIFFERENT and summary["functions_gained_difference"] == ["hidden"]
    found = [c for c in rec["calls"] if c["outcome"] == "differs"]
    assert len(found) == 1 and found[0]["origin"] == "proposed" and found[0]["from"] == "proposer: test proposer"
    assert found[0]["reasoning"] == "the branch" and found[0]["source"] == 1 and found[0]["target"] == 2
    assert all("from" in c for c in rec["calls"])
    assert {c["from"] for c in rec["calls"]} == {"the fixed value kinds", "proposer: test proposer"}  # no data here
    assert "1 proposed (proposer: test proposer)" in rec["reason"]
    mm = rec["model_mode"]
    assert (mm["proposed_made"], mm["rejected"], mm["found_difference"]) == (1, 0, 1)
    assert mm["verdict_before"].startswith("NO DIFFERENCE IN") and mm["verdict_after"] == DIFFERENT
    assert len(mm["rounds"]) == 1


def test_the_report_gives_per_function_made_rejected_and_found(tmp_path: Any) -> None:
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    summary, recs = _run_mode(tmp_path, [_hidden_pair()], src, tgt, _proposer_script(tmp_path, FINDS))
    res = {"source": {"endpoint": "oracle://x", "version": "o"}, "target": {"endpoint": "postgres://y", "version": "p"},
           "started": "s", "finished": "f", "seconds": 1, "tool": {"version": "0.1.0"}, "rows": {},
           "summary": {"verdicts": {"function": {DIFFERENT: 1}}, "left_out": {}, "differ": 1, "same_with_type_change": 0},
           "exit_code": 1, "objects": list(recs.values()), "left_out": [], "model_mode": summary}
    md = report.markdown(res)
    assert "## Model mode" in md and "| hidden | NO DIFFERENCE IN" in md
    assert "proposed calls that found a difference (1)" in md and "the branch" in md
    assert "proposed; from proposer: test proposer" in md
    assert md.index("Sent to the proposer") < md.index("| function | verdict before")
    line = cli.summary_line(dict(res, summary=dict(res["summary"], compared={"function": 1})), "out")
    assert "model mode: 1 functions to the proposer, 1 proposed calls made, 0 rejected, 1 gained a difference" in line


def test_the_proposer_command_gets_no_database_password(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", "not-for-the-proposer")
    script = _proposer_script(tmp_path, "open(os.path.join(D, 'env.json'), 'w').write(json.dumps(dict(os.environ)))\n")
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    _run_mode(tmp_path, [_hidden_pair()], src, tgt, script, password_envs=("SQLVERIFY_SOURCE_PASSWORD",))
    env = json.load(open(os.path.join(str(tmp_path), "exchange", "round-1", "env.json")))
    assert "SQLVERIFY_SOURCE_PASSWORD" not in env and env["SQLVERIFY_ROUND"] == "1"


def test_a_relative_exchange_folder_reaches_the_command(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    fp = _hidden_pair()
    recs, kept = {}, {}
    recs["hidden"], kept["hidden"] = _default(src, tgt, fp)
    ms = ModelSettings(exchange_dir="rel/exchange", command=_proposer_script(tmp_path, FINDS), rounds=1)
    model_mode.run(src, tgt, {"hidden": fp}, recs, kept, ms, 5, lambda r, f: None)
    assert recs["hidden"]["verdict"] == DIFFERENT
    assert os.path.exists(os.path.join(str(tmp_path), "rel", "exchange", "round-1", "f0001_hidden.proposal.json"))


def test_without_a_command_the_verifier_waits_for_done(tmp_path: Any) -> None:
    """The plain file exchange: an agent or a person writes the proposal files and then the file DONE."""
    import threading
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    rdir = os.path.join(str(tmp_path), "exchange", "round-1")

    def person() -> None:
        import time
        while not os.path.exists(os.path.join(rdir, "f0001_hidden.task.json")):
            time.sleep(0.1)
        with open(os.path.join(rdir, "f0001_hidden.proposal.json"), "w") as f:
            json.dump({"task_id": "f0001_hidden", "proposals": [{"arguments": ["4242", None], "reasoning": "r"}]}, f)
        open(os.path.join(rdir, "DONE"), "w").close()
    th = threading.Thread(target=person)
    th.start()
    summary, recs = _run_mode(tmp_path, [_hidden_pair()], src, tgt, "", rounds=1)
    th.join()
    assert recs["hidden"]["verdict"] == DIFFERENT
    assert open(os.path.join(rdir, "INSTRUCTIONS.md")).read().strip() == model_mode.instructions("files").strip()


def test_the_task_file_holds_sources_types_and_calls_and_can_leave_values_out(tmp_path: Any) -> None:
    fp = _pair("hidden", [Param("P_N", "NUMBER"), Param("P_T", "VARCHAR2")],
               [Param("p_n", "numeric"), Param("p_t", "character varying")], "ORACLE BODY", "PG BODY")
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    rec, _ = _default(src, tgt, fp)
    t = model_mode.task_record("f0001_hidden", fp, rec, "oracle", "postgres", 1, 60, False)
    assert t["source"]["source_text"] == "ORACLE BODY" and t["target"]["source_text"] == "PG BODY"
    assert [p["kind"] for p in t["source"]["parameters"]] == ["number", "text"]
    assert t["target"]["parameters"][1]["type"] == "character varying"
    assert len(t["calls_made"]) == len(rec["calls"]) and t["calls_made"][0]["source_result"] != "(left out)"
    t2 = model_mode.task_record("f0001_hidden", fp, rec, "oracle", "postgres", 1, 60, True)
    assert all(c["source_result"] == c["target_result"] == "(left out)" for c in t2["calls_made"])
    assert all(c["outcome"] for c in t2["calls_made"]) and t2["outcome_values_included"] is False
    # every argument already made is written in the proposal format and passes the checks
    for c in t["calls_made"]:
        for v, sp, tp in zip(c["arguments"], fp.src.params, fp.tgt.params):
            assert not check_value(v, sp, "oracle", tp, "postgres")[1] or isinstance(v, str), v


# ---------------------------------------------------------------- the Anthropic API proposer, against a stand-in

class _Block:
    def __init__(self, type_: str, text: str = "") -> None:
        self.type, self.text = type_, text


class _Usage:
    input_tokens, output_tokens = 1234, 567


class _Msg:
    def __init__(self, text: str, stop: str = "end_turn") -> None:
        self.content = [_Block("thinking"), _Block("text", text)]
        self.model, self.stop_reason, self.usage, self.stop_details = "claude-opus-5-5", stop, _Usage(), None


class _Stream:
    def __init__(self, msg: _Msg) -> None:
        self.msg = msg

    def __enter__(self) -> "_Stream":
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    def get_final_message(self) -> _Msg:
        return self.msg


class StandIn:
    """Records the requests; answers with a fixed text. No request leaves the machine."""

    def __init__(self, answer: str, stop: str = "end_turn") -> None:
        self.requests: list[dict] = []
        self.answer, self.stop = answer, stop
        outer = self

        class _M:
            def stream(self, **kw: Any) -> _Stream:
                outer.requests.append(kw)
                return _Stream(_Msg(outer.answer, outer.stop))
        self.messages = _M()
        self.beta = type("B", (), {"messages": _M()})()


def test_the_api_proposer_sends_the_template_and_writes_the_answer_as_written(tmp_path: Any) -> None:
    pytest.importorskip("anthropic")
    answer = 'Here:\n```json\n{"task_id": "f0001_hidden", "proposals": [{"arguments": ["4242", "q"], ' \
             '"reasoning": "branch"}]}\n```'
    client = StandIn(answer)
    task = {"task_id": "f0001_hidden", "function": "hidden", "round": 1, "calls_made": []}
    tp = os.path.join(str(tmp_path), "f0001_hidden.task.json")
    json.dump(task, open(tp, "w"))
    info = proposer_api.propose_all([tp], str(tmp_path), model_mode.DEFAULT_MODEL, "high", "default", client)
    kw = client.requests[0]
    assert kw["model"] == "claude-opus-5-5" and kw["thinking"] == {"type": "adaptive"}
    assert kw["output_config"] == {"effort": "high"} and kw["max_tokens"] == 64000
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert kw["system"] == model_mode.instructions("api")
    assert json.dumps(task, ensure_ascii=False, indent=1) in kw["messages"][0]["content"]
    assert open(os.path.join(str(tmp_path), "f0001_hidden.proposal.json")).read() == answer.split("```json\n")[1][:-4]
    assert info["f0001_hidden"]["model_served"] == "claude-opus-5-5"
    assert (info["f0001_hidden"]["input_tokens"], info["f0001_hidden"]["output_tokens"]) == (1234, 567)
    # without the fallback the plain endpoint is used, and the instructions are the file exchange's words but for
    # the delivery section
    client2 = StandIn(answer)
    proposer_api.propose_all([tp], str(tmp_path), "some-other-model", "medium", "none", client2)
    assert "fallbacks" not in client2.requests[0] and client2.requests[0]["model"] == "some-other-model"
    common = model_mode.instructions("api").split("Answer with the proposal object only")[0]
    assert model_mode.instructions("files").startswith(common)


def test_the_api_proposer_answer_is_checked_like_any_proposal(tmp_path: Any) -> None:
    pytest.importorskip("anthropic")
    for answer, stop, want in (("I cannot help with that.", "end_turn", "not valid JSON"),
                               ('{"task_id": "f0001_hidden", "proposals": [{"arguments": "DROP TABLE t"}]}',
                                "end_turn", ""),
                               ("", "refusal", "no proposal file")):
        d = os.path.join(str(tmp_path), stop + str(len(answer)))
        os.makedirs(d)
        tp = os.path.join(d, "f0001_hidden.task.json")
        json.dump({"task_id": "f0001_hidden", "function": "hidden"}, open(tp, "w"))
        proposer_api.propose_all([tp], d, "claude-opus-5-5", "high", "default", StandIn(answer, stop))
        fp = _hidden_pair()
        r = read_proposals(os.path.join(d, "f0001_hidden.proposal.json"), _task(fp), fp, "oracle", "postgres",
                           set(), 60)
        assert not r["accepted"]
        if want:
            assert want in r["file"]
        else:
            assert r["rejected"][0]["reason"].startswith("not values only")


def test_the_api_proposer_records_the_served_model_on_each_call(tmp_path: Any, monkeypatch: pytest.MonkeyPatch
                                                                 ) -> None:
    pytest.importorskip("anthropic")
    client = StandIn('{"task_id": "f0001_hidden", "proposals": [{"arguments": ["4242", "q"], "reasoning": "b"}]}')
    monkeypatch.setattr(proposer_api, "make_client", lambda: client)
    src, tgt = Stub("oracle", _ora_hidden), Stub("postgres", _pg_hidden)
    recs, kept = {}, {}
    fp = _hidden_pair()
    recs["hidden"], kept["hidden"] = _default(src, tgt, fp)
    ms = ModelSettings(proposer="anthropic", exchange_dir=os.path.join(str(tmp_path), "x"))
    summary = model_mode.run(src, tgt, {"hidden": fp}, recs, kept, ms, 5, lambda r, f: None)
    found = [c for c in recs["hidden"]["calls"] if c["outcome"] == "differs"]
    assert found[0]["from"] == "proposer: Anthropic API, model claude-opus-5-5"
    assert recs["hidden"]["model_mode"]["rounds"][0]["api"]["output_tokens"] == 567
    assert summary["settings"]["model"] == "claude-opus-5-5"


# ---------------------------------------------------------------- the README

README = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()


def test_the_readme_says_what_leaves_the_machine_before_how_to_turn_it_on() -> None:
    sec = README.split("\n## Model mode", 1)[1].split("\n## ", 1)[0]
    first = sec.index("### What leaves the machine")
    assert first < sec.index("### How to turn it on") < sec.index("### The file exchange")
    for words in ("function's source", "parameter", "--omit-outcome-values", "--model-mode", "claude-opus-5-5",
                  "ANTHROPIC_API_KEY"):
        assert words in sec, words
    assert "Views are verified" in README and "Functions are tested, never certified" in README


