"""Fix round: one test or more for each of six changes.

1. A value that changes between two reads on one side is detected whichever engine's clock is coarser: a side's read
   again starts more than one whole second after its first read ended.
2. No call passes a number of more than 38 significant digits; a proposal with one is rejected with that reason.
3. Functions that read the engine's own catalogs are left out as not comparable, with the catalog named.
4. Functions without parameters are not sent to a proposer.
5. The Anthropic API proposer stops at once with a clear message and exit code 2 when no key is set.
6. The README states the measured figures and the limit, and no placeholder.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import types
from typing import Any

import pytest

from sqlverify import cli, functions, model_mode, proposer_api, runner, views
from sqlverify.engines.base import Catalog, Engine, Function, Param, Result, View
from sqlverify.functions import FnPair, build_tuples, check_function, run_calls, significant_digits
from sqlverify.model_mode import ModelSettings, check_value, read_proposals
from sqlverify.sources import catalog_closure, catalogs_named
from sqlverify.verdicts import DIFFERENT, NO_DIFFERENCE, UNDEFINED

from test_model_mode import Stub, _default, _hidden_pair, _pair, _proposer_script, _run_mode  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- 1. the view that flips

class ClockView(Engine):
    """One view of two columns: a document number, and a day count read from a clock of whole seconds (as Oracle's
    SYSDATE). Every read records when it started and ended (time.monotonic())."""

    def __init__(self, engine: str, whole_second_clock: bool) -> None:
        super().__init__(None)
        self.engine = engine
        self.clock = whole_second_clock
        self.reads: list[tuple[float, float]] = []

    def run(self, sql: str) -> Result:
        cols = [("DOCUMENTNO", "varchar"), ("DAYS", "numeric")]
        if sql.endswith("WHERE 1 = 0"):
            return Result(cols, [])
        t0 = time.monotonic()
        if self.clock:  # a fraction of a day that moves only when the whole second moves
            days = {"dec": str(round((math.floor(time.time()) % 86400) / 86400 + 30, 12))}
        else:  # an integer day count: the same all day
            days = {"dec": "30"}
        self.reads.append((t0, time.monotonic()))
        return Result(cols, [["A-1", days]])


def test_a_whole_second_clock_on_one_side_is_always_seen_to_change() -> None:
    # Before the fix the read again came at once, and whether the whole second moved in between decided the verdict
    # (DIFFERENT when it did not, UNDEFINED when it did). Now the clock column is set aside every time.
    for _ in range(3):
        src, tgt = ClockView("oracle", True), ClockView("postgres", False)
        v = View("APP", "RV_SLOW")
        rec = views.compare_view(src, tgt, v, v)
        assert rec["verdict"] == UNDEFINED, rec["reason"]
        assert rec["set_aside"]["changed_on_source"] == ["DAYS"]
        assert rec["set_aside"]["rest"] == "equal"


def test_a_sides_read_again_starts_more_than_a_second_after_its_first_read() -> None:
    src, tgt = ClockView("oracle", True), ClockView("postgres", False)
    v = View("APP", "RV_SLOW")
    views.compare_view(src, tgt, v, v)
    for eng in (src, tgt):
        (_, first_end), (again_start, _) = eng.reads[0], eng.reads[1]
        assert again_start - first_end > 1.0
    assert views.READ_GAP_S > 1.0


# ---------------------------------------------------------------- 2. numbers of more than 38 digits

def test_significant_digits() -> None:
    import decimal
    assert significant_digits(decimal.Decimal("1.000000000000000000000000000000000000001")) == 40
    assert significant_digits(decimal.Decimal("9999999999999999999999999999999999999900")) == 38
    assert significant_digits(decimal.Decimal("0")) == 0
    assert functions.both_hold([{"dec": "1.2345678901234567890123456789012345678"}, "x", None])
    assert not functions.both_hold([{"dec": "1.234567890123456789012345678901234567891"}])
    assert not functions.both_hold([10 ** 39 + 1])


def test_a_proposal_with_a_number_of_more_than_38_digits_is_rejected_with_that_reason(tmp_path: Any) -> None:
    fp = _hidden_pair()
    sp, tp = fp.src.params[0], fp.tgt.params[0]
    assert check_value("12345678901234567890123456789012345678", sp, "oracle", tp, "postgres")[1] == ""
    v, why = check_value("123.0000000000000000000000000000000000001", sp, "oracle", tp, "postgres")
    assert v is None and why == functions.NUMBER_TOO_LONG
    assert "38 significant digits" in why and "cannot both hold" in why
    task = {"task_id": "f0001_hidden"}
    p = os.path.join(str(tmp_path), "f0001_hidden.proposal.json")
    with open(p, "w", encoding="utf-8") as f:  # the second number is a JSON number of 41 digits, written as text
        f.write('{"task_id": "f0001_hidden", "proposals": ['
                '{"arguments": ["1.000000000000000000000000000000000000001", "a"], "reasoning": "40 digits"}, '
                '{"arguments": [1.0000000000000000000000000000000000000001, "b"], "reasoning": "41"}, '
                '{"arguments": ["4242", "c"], "reasoning": "fine"}]}')
    rd = read_proposals(p, task, fp, "oracle", "postgres", set(), 60)
    assert [a["values"][0] for a in rd["accepted"]] == [{"dec": "4242"}]
    assert rd["rejected_count"] == 2
    assert all(r["reason"].endswith(functions.NUMBER_TOO_LONG) for r in rd["rejected"])
    assert rd["by_reason"] == {"argument: " + functions.NUMBER_TOO_LONG: 2}


def test_no_default_call_passes_a_number_of_more_than_38_digits() -> None:
    # a function whose data hold a number of 40 digits and whose source compares its parameter with one
    long = "1.000000000000000000000000000000000000001"
    fp = _pair("longnum", [Param("P_N", "NUMBER")], [Param("p_n", "numeric")],
               "BEGIN IF p_n = %s THEN RETURN 1; END IF; RETURN 0; END;" % long,
               "BEGIN IF p_n = %s THEN RETURN 1; END IF; RETURN 0; END;" % long)
    src = Stub("oracle", lambda n: 0)
    tgt = Stub("postgres", lambda n: 0)
    tup = build_tuples(src, Catalog(schemas=["APP"]), set(), fp, {})
    assert all(functions.both_hold(t["values"]) for t in tup["tuples"])
    assert any("not called" in n and "38 significant digits" in n for n in tup["notes"])
    # the last guard: run_calls makes no call of a tuple holding one
    calls, _, made = run_calls(src, tgt, fp, [{"tid": "x", "origin": "edge", "values": [{"dec": long}]},
                                             {"tid": "y", "origin": "edge", "values": [{"dec": "2"}]}], 5)
    assert [c["tid"] for c in calls] == ["y"] and made == 4
    assert not any(long in s for s in src.statements + tgt.statements)


# ---------------------------------------------------------------- 3. catalogs

def test_the_catalogs_of_each_engine_are_named() -> None:
    ora = ("FUNCTION f(p VARCHAR2) RETURN VARCHAR2 IS v VARCHAR2(4000); BEGIN SELECT search_condition INTO v FROM "
           "USER_CONSTRAINTS WHERE constraint_name = p; -- ALL_TABLES in a comment\n RETURN v; END;")
    assert catalogs_named(ora, "oracle") == ["USER_CONSTRAINTS"]
    assert catalogs_named("SELECT sid INTO v FROM v$session; x := 'USER_TABLES';", "oracle") == ["V$SESSION"]
    assert catalogs_named("SELECT ad_user_id, user_id, my_user_tables FROM ad_user", "oracle") == []
    assert catalogs_named("SELECT 1 FROM dual", "oracle") == []
    pg = "BEGIN SELECT pg_get_constraintdef(c.oid) INTO v FROM pg_catalog.pg_constraint c; RETURN v; END;"
    assert catalogs_named(pg, "postgres") == ["pg_get_constraintdef", "pg_constraint"]
    assert catalogs_named("SELECT count(*) FROM information_schema.columns", "postgres") == \
        ["information_schema.columns"]
    assert catalogs_named("SELECT pg_typeof(x), user_constraints FROM t", "postgres") == []
    assert catalogs_named("SELECT name FROM sys.objects; SELECT sys.fn_x(1)", "mssql") == ["sys.objects"]
    assert catalogs_named("SELECT 1 FROM sysibm.sysdummy1, syscat.tables", "db2") == ["SYSCAT.TABLES"]


def test_a_function_reading_a_catalog_is_left_out_as_not_comparable_with_the_catalog_named() -> None:
    ora_src = "FUNCTION ad_dba_user_const_searchcond(p VARCHAR2) RETURN VARCHAR2 IS v LONG; BEGIN SELECT " \
              "search_condition INTO v FROM user_constraints WHERE constraint_name = p; RETURN v; END;"
    pg_src = "DECLARE v text; BEGIN SELECT search_condition INTO v FROM user_constraints WHERE constraint_name " \
             "= $1; RETURN v; END;"
    ora_wrap = "FUNCTION wrap(p VARCHAR2) RETURN VARCHAR2 IS BEGIN RETURN ad_dba_user_const_searchcond(p); END;"
    plain = "FUNCTION plain(p NUMBER) RETURN NUMBER IS BEGIN RETURN p + 1; END;"
    names = ("ad_dba_user_const_searchcond", "wrap", "plain")
    texts_s = (ora_src, ora_wrap, plain)
    texts_t = (pg_src, "BEGIN RETURN ad_dba_user_const_searchcond($1); END;", "BEGIN RETURN $1 + 1; END;")
    types_s = ("VARCHAR2", "VARCHAR2", "NUMBER")
    types_t = ("character varying", "character varying", "numeric")
    scat = Catalog(schemas=["TAD"], functions=[Function("TAD", n.upper(), [Param("P", ts)], ts, s)
                                               for n, s, ts in zip(names, texts_s, types_s)],
                   units={n: s for n, s in zip(names, texts_s)})
    tcat = Catalog(schemas=["public"], functions=[Function("public", n, [Param("p", tt)], tt, s)
                                                  for n, s, tt in zip(names, texts_t, types_t)],
                   units={n: s for n, s in zip(names, texts_t)})
    src, tgt = Stub("oracle", lambda p: p), Stub("postgres", lambda p: p)
    eligible, left, _ = functions.select(src, tgt, scat, tcat)
    assert [fp.name for fp in eligible] == ["plain"]
    why = left["ad_dba_user_const_searchcond"]
    assert why.startswith("not comparable: reads the engine's own catalog")
    assert "source: USER_CONSTRAINTS" in why and "target" not in why.split("alike:")[1]
    assert left["wrap"].startswith("not comparable") and "calls ad_dba_user_const_searchcond (USER_CONSTRAINTS)" in \
        left["wrap"]
    assert catalog_closure({"a": "select 1 from dual"}, "oracle") == {"a": []}


# ---------------------------------------------------------------- 4. no parameters

def test_a_function_without_parameters_is_not_sent_to_a_proposer(tmp_path: Any) -> None:
    none_fp = _pair("noargs", [], [])
    hid = _hidden_pair()
    src = Stub("oracle", lambda *a: 0 if not a else (None if a[0] is None else 0))
    tgt = Stub("postgres", lambda *a: 0 if not a else (None if a[0] is None else 0))
    cmd = _proposer_script(tmp_path, """
        open(os.path.join(D, "seen.txt"), "w").write("\\n".join(sorted(glob.glob(os.path.join(D, "*.task.json")))))
    """)
    summary, recs = _run_mode(tmp_path, [none_fp, hid], src, tgt, cmd, rounds=1)
    assert recs["noargs"]["verdict"] == NO_DIFFERENCE and "model_mode" not in recs["noargs"]
    assert summary["functions_sent"] == 1 and summary["not_sent_no_parameters"] == ["noargs"]
    rdir = os.path.join(str(tmp_path), "exchange", "round-1")
    tasks = [f for f in os.listdir(rdir) if f.endswith(".task.json")]
    assert tasks == ["f0001_hidden.task.json"]


# ---------------------------------------------------------------- 5. no key

ARGS = ["--source", "oracle://A@127.0.0.1:1/S", "--target", "postgresql://a@127.0.0.1:1/d", "--model-mode",
        "--proposer", "anthropic"]
CRED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_CONFIG_DIR",
            "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_FEDERATION_RULE_ID",
            "ANTHROPIC_ORGANIZATION_ID")


def _no_run(*a: Any, **k: Any) -> None:
    raise AssertionError("the run started: nothing may be connected to without a key")


def test_the_api_proposer_without_a_key_stops_at_once_with_exit_code_2(tmp_path: Any, monkeypatch: pytest.MonkeyPatch,
                                                                     capsys: pytest.CaptureFixture) -> None:
    # a stand-in SDK whose client, like the real one, is made without complaint when no credential is found
    fake = types.ModuleType("anthropic")

    class Anthropic:
        def __init__(self) -> None:
            self.api_key = os.environ.get("ANTHROPIC_API_KEY") or None
            self.auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or None
            self.credentials = None
    fake.Anthropic = Anthropic  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    for k in CRED_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cli, "run", _no_run)
    t0 = time.time()
    code = cli.main(ARGS + ["--out", str(tmp_path / "o")])
    err = capsys.readouterr().err
    assert code == 2 and time.time() - t0 < 5
    assert "sqlverify: could not run: the Anthropic API proposer has no key" in err
    assert "ANTHROPIC_API_KEY" in err and "--proposer files" in err
    assert not os.path.exists(tmp_path / "o" / "report.json")
    # with a key present the same check passes (the value is never shown)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-value-not-a-key")
    ms = cli.model_settings(cli.build_parser().parse_args(ARGS + ["--out", "o"]))
    assert ms.proposer == "anthropic"
    assert "test-value-not-a-key" not in capsys.readouterr().err


def test_the_real_sdk_without_a_key_stops_too(tmp_path: Any, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture) -> None:
    pytest.importorskip("anthropic")
    for k in CRED_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no profile of this machine's user is found
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(cli, "run", _no_run)
    code = cli.main(ARGS + ["--out", str(tmp_path / "o")])
    assert code == 2
    assert "the Anthropic API proposer has no key" in capsys.readouterr().err
    with pytest.raises(RuntimeError, match="has no key"):
        proposer_api.propose_all([], str(tmp_path), "m", "high", "none")


# ---------------------------------------------------------------- 6. the README

README = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()


def test_the_readme_states_the_measured_figures_and_the_limit_and_no_placeholder() -> None:
    sec = README.split("\n## Model mode", 1)[1].split("\n## ", 1)[0]
    assert "PLACEHOLDER" not in README
    flat = " ".join(sec.split())
    for words in ("50 functions", "12,458 calls", "0 of the 50", "7 of 60", "strict rule", "3 under the looser",
                  "exercised 24", "12 return NULL for every call",
                  "tables they read are empty in the demonstration data", "10 return one constant",
                  "4 have no parameters"):
        assert words in flat, words
    assert "found 0 of the 50 to differ" in flat
    assert "found 7 of 60 functions reported with no difference to differ under the strict rule" in flat
    assert "of the 50 functions, the checker's calls exercised 24" in flat
