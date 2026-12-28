"""Phase 3 live: procedures, functions that change data, cursor results and table functions, Oracle against
PostgreSQL. Skipped unless SQLVERIFY_TEST_ORA (a schema used for tests only: the objects of
tests/fixtures/oracle_effects.sql, all named EF_..., are dropped and created in it) with SQLVERIFY_TEST_ORA_PASSWORD,
and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases: the database
sqlverify_effects is dropped and created) are set. The Oracle user needs CREATE JOB (for the fixture's routine that
would start a job, which must never be called).

What is shown: without the two options nothing that changes data is called (every table's rows and every sequence
are as before, on both sides); with them, each routine gets the verdict its fixture was written for, the routines
that commit, truncate, start a job or run an autonomous transaction are left out and never called, the sequences that
moved are listed, and the copy holds the same rows after the run. The guard is forced: a routine that commits is
called despite the rules, on each engine, and the run stops at that call."""
from __future__ import annotations

import json
import os

import pytest

from effects_fixtures import drop_oracle, drop_postgres, load_oracle, load_postgres, oracle_state, postgres_state
from sqlverify import capture, cli, effects
from sqlverify.endpoint import parse
from sqlverify.engines import connect
from sqlverify.engines.base import TransactionEscaped

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
OPEN = ["--compare-effects"]


@pytest.fixture(scope="module")
def estate() -> str:
    """The fixture on both sides; removed at the end (the other live tests read the whole Oracle schema)."""
    load_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    yield load_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD")
    drop_oracle(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    drop_postgres(PG, "SQLVERIFY_TEST_PG_PASSWORD")


def _run(target: str, out: str, extra: list, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict]:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    only = [] if "--only" in extra else ["--only", "^ef_"]
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--out", out] + only + extra)
    path = os.path.join(out, "report.json")
    return code, (json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {})


def _states(target: str) -> tuple[dict, dict]:
    return oracle_state(ORA, "SQLVERIFY_TEST_ORA_PASSWORD"), postgres_state(PG, "SQLVERIFY_TEST_PG_PASSWORD")


def test_without_the_door_nothing_that_changes_data_is_called(estate: str, tmp_path: os.PathLike,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    before = _states(estate)
    code, res = _run(estate, os.path.join(str(tmp_path), "closed"), [], monkeypatch)
    assert code == 1  # ef_cubes differs: a table function, compared without the door
    after = _states(estate)
    assert after == before, "a table or a sequence moved without the door"
    kinds = {o["name"]: o["kind"] for o in res["objects"]}
    assert "procedure" not in kinds.values()
    assert not [o for o in res["objects"] if o.get("compared_by") == "effects"]
    # the functions that change no data and that SQL cannot call are compared (items 6 and 7)
    v = {o["name"]: o["verdict_text"] for o in res["objects"]}
    assert v["ef_squares"].startswith("NO DIFFERENCE") and v["ef_cubes"] == "DIFFERENT"
    assert v["ef_name_parts"].startswith("NO DIFFERENCE") and v["ef_pkg_ord.totals"].startswith("NO DIFFERENCE")
    lt = [o for o in res["objects"] if o["name"] == "ef_long_text"][0]
    assert lt["outcomes"].get("too_long", 0) <= 1  # only a result longer than PL/SQL hands back (32767 bytes)
    assert any(c.get("through_plsql") for c in lt["calls"]) or lt["outcomes"].get("same", 0) > 30
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert left["ef_bump_credit"].startswith("changes data")
    assert left["ef_pkg_ord.add_line"].startswith("a procedure")


def test_one_option_alone_stops_before_connecting(estate: str, tmp_path: os.PathLike,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ.get("SQLVERIFY_TEST_ORA_PASSWORD", "x"))
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ.get("SQLVERIFY_TEST_PG_PASSWORD", "x"))
    for extra in (["--compare-effects"], ["--compare-effects", "--source-is-a-copy"], ["--copy-rows"],
                  ["--copy-rows", "--target-is-a-copy"]):
        out = os.path.join(str(tmp_path), "half")
        assert cli.main(["--source", ORA, "--target", estate, "--out", out] + extra) == 2
        assert not os.path.exists(out)


EXPECTED = {
    "ef_add_order": "NO DIFFERENCE", "ef_add_order2": "NO DIFFERENCE", "ef_close_customer": "NO DIFFERENCE",
    "ef_customer_orders": "NO DIFFERENCE", "ef_bump_credit": "NO DIFFERENCE", "ef_pkg_ord.add_line": "NO DIFFERENCE",
    "ef_set_credit": "DIFFERENT EFFECTS", "ef_log_note": "DIFFERENT EFFECTS", "ef_rename_customer": "DIFFERENT EFFECTS",
    "ef_customer_orders2": "DIFFERENT EFFECTS", "ef_archive_order": "DIFFERENT EFFECTS",
    "ef_check_amount": "ERROR ON ONE SIDE", "ef_cubes": "DIFFERENT", "ef_squares": "NO DIFFERENCE",
    "ef_name_parts": "NO DIFFERENCE", "ef_pkg_ord.totals": "NO DIFFERENCE", "ef_touch_big": "NO DIFFERENCE",
}
NEVER = ["ef_p_commits", "ef_p_calls_committer", "ef_p_truncates", "ef_p_job", "ef_p_autonomous",
         "ef_p_auto_trigger"]


def test_with_the_door_each_routine_gets_its_verdict(estate: str, tmp_path: os.PathLike,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    before = _states(estate)
    out = os.path.join(str(tmp_path), "open")
    code, res = _run(estate, out, OPEN, monkeypatch)
    assert code == 1
    v = {o["name"]: o for o in res["objects"]}
    for name, want in EXPECTED.items():
        assert v[name]["verdict_text"].startswith(want), (name, v[name]["verdict_text"], v[name]["reason"])
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    for name in NEVER:
        assert left[name].startswith("never called"), (name, left.get(name))
    assert "COMMIT" in left["ef_p_commits"] and "autonomous" in left["ef_p_autonomous"]
    assert "trigger" in left["ef_p_auto_trigger"].lower() and "DBMS_SCHEDULER" in left["ef_p_job"]
    assert left["ef_only_on_oracle"] == "no counterpart on the target"
    # what is by nature is set aside and named: the sequence key, the clock column, the trigger's audit row
    add = v["ef_add_order"]
    assert "ef_orders.id" in add["by_nature"]["columns"] and "ef_orders.created" in add["by_nature"]["columns"]
    assert "p_id" in add["by_nature"]["outputs"]
    # the evidence names the table, the key, the column and both values
    sc = v["ef_set_credit"]["evidence"]["differing_calls"]
    assert any(d.get("table") == "ef_customers" and "CREDIT" in d.get("differing_columns", [])
               for c in sc for d in c.get("differences", []))
    assert any(d["what"].startswith("a table written on the target only")
               for c in v["ef_archive_order"]["evidence"]["differing_calls"] for d in c["differences"])
    assert any(d["what"] == "OUT value" for c in v["ef_rename_customer"]["evidence"]["differing_calls"]
               for d in c["differences"])
    assert v["ef_add_order2"].get("pairing_note", "").startswith("a procedure with OUT parameters on the source, a "
                                                                 "function")
    # the copy holds the same rows; only the sequences moved, and they are listed
    after = _states(estate)
    for side, b, a in (("source", before[0], after[0]), ("target", before[1], after[1])):
        assert {k: x for k, x in b.items() if not k.startswith("seq ")} == \
            {k: x for k, x in a.items() if not k.startswith("seq ")}, side
    moved = {(m["side"], m["sequence"].split(".")[-1].lower()) for m in res["effects"]["sequences_moved"]}
    assert ("target", "ef_ord_seq") in moved and ("target", "ef_aud_seq") in moved
    assert ("source", "ef_ord_seq") in moved and ("source", "ef_aud_seq") in moved
    pg_moved = {k[4:] for k in before[1] if k.startswith("seq ") and before[1][k] != after[1][k]}
    assert pg_moved == {s for side, s in moved if side == "target"}
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    assert "## Procedures and functions compared by their effects, outputs or rows" in md
    assert "### Sequences that moved" in md and "ef_set_credit (procedure): DIFFERENT EFFECTS" in md


def test_a_table_over_the_limit_leaves_its_writers_out(estate: str, tmp_path: os.PathLike,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    code, res = _run(estate, os.path.join(str(tmp_path), "limit"), OPEN + ["--effects-max-rows", "4",
                                                                           "--only", "touch_big|check_amount"],
                     monkeypatch)
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert "more than 4 rows" in left["ef_touch_big"] and "EF_BIG_T" in left["ef_touch_big"].upper()
    assert "ef_touch_big" not in {o["name"] for o in res["objects"]}


def test_acceptance_and_since_the_last_run_cover_procedures(estate: str, tmp_path: os.PathLike,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    d = str(tmp_path)
    acc = os.path.join(d, "accept.toml")
    code, res1 = _run(estate, os.path.join(d, "r1"), OPEN + ["--only", "set_credit|close_customer",
                                                            "--write-acceptance", acc], monkeypatch)
    assert code == 1
    text = open(acc, encoding="utf-8").read()
    assert 'object = "ef_set_credit"' in text and 'kind = "procedure"' in text
    text = text.replace('reason = ""', 'reason = "the port rounds credits; agreed"').replace('by = ""', 'by = "dba"')
    with open(acc, "w", encoding="utf-8") as f:
        f.write(text)
    code, res2 = _run(estate, os.path.join(d, "r2"), OPEN + ["--only", "set_credit|close_customer", "--accept", acc,
                                                            "--previous", os.path.join(d, "r1", "report.json")],
                      monkeypatch)
    assert code == 0
    cats = {r["name"]: r["category"] for r in res2["since_last_run"]["objects"]}
    assert cats["ef_close_customer"] == "UNCHANGED" and cats["ef_set_credit"] == "UNCHANGED"
    assert [o["name"] for o in res2["objects"] if o.get("accepted")] == ["ef_set_credit"]


# ---------------------------------------------------------------- the guard, forced

def _engine(url: str, env: str):  # noqa: ANN202
    ep = parse(url, env)
    ep.time_zone = "UTC"
    return connect(ep)


def test_the_guard_stops_an_oracle_routine_that_commits(estate: str) -> None:
    """EF_P_COMMITS is left out by the rules; here it is called all the same, with COMMIT in PL/SQL allowed for the
    session (the tool refuses it otherwise: ORA-00034, shown first)."""
    from sqlverify.engines.base import Function, Param
    eng = _engine(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    try:
        fn = Function(eng.ep.user.upper(), "EF_P_COMMITS", [Param("p_n", "NUMBER")], "", kind="procedure")
        cap = capture.Capturer(eng, "source", 30)
        refused = cap.run("procedure ef_p_commits(7)", lambda: eng.call_block(fn, fn.params, [{"dec": "7"}], ""), [])
        assert refused.outcome["kind"] == "error" and "ORA-00034" in refused.outcome["error"]
        eng.close()
        eng = _engine(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
        eng.allow_commit_in_procedure = True  # bypass the session's refusal: the guard must see the commit
        cap = capture.Capturer(eng, "source", 30)
        with pytest.raises(TransactionEscaped) as e:
            cap.run("procedure ef_p_commits(8)", lambda: eng.call_block(fn, fn.params, [{"dec": "8"}], ""), [])
        assert "procedure ef_p_commits(8) on the source" in str(e.value)
        r = eng.run("SELECT COUNT(*) FROM EF_MARKER WHERE n = 8")
        assert r.rows[0][0] in (1, {"dec": "1"})  # the damage is this one call
        eng.run("DELETE FROM EF_MARKER WHERE n = 8")
    finally:
        eng.close()


def test_the_guard_stops_a_postgres_call_that_commits(estate: str) -> None:
    """A PostgreSQL routine cannot commit inside the transaction the tool opens (a procedure's COMMIT fails there:
    shown first); a COMMIT sent as the action stands for one that did."""
    from sqlverify.engines.base import Function, Param
    eng = _engine(estate, "SQLVERIFY_TEST_PG_PASSWORD")
    try:
        fn = Function("app3", "ef_p_commits", [Param("p_n", "numeric")], "void", kind="procedure")
        fn.all_params = [Param("p_n", "numeric")]  # type: ignore[attr-defined]
        cap = capture.Capturer(eng, "target", 30)
        r = cap.run("procedure ef_p_commits(7)", lambda: eng.call_effects(fn, fn.all_params, [{"dec": "7"}]), [])
        assert r.outcome["kind"] == "error" and "invalid transaction termination" in r.outcome["error"]

        def commits() -> tuple[str, dict]:
            eng.conn.execute("INSERT INTO app3.ef_marker VALUES (8)")
            eng.conn.execute("COMMIT")
            return "COMMIT", {"kind": "value", "outputs": {}}
        with pytest.raises(TransactionEscaped) as e:
            cap.run("a statement that commits", commits, [])
        assert "on the target" in str(e.value)
        eng.run("DELETE FROM app3.ef_marker WHERE n = 8")
    finally:
        eng.close()


def test_a_guard_stop_in_a_run_is_exit_code_2(estate: str, tmp_path: os.PathLike,
                                              monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """The filter bypassed in a whole run: a routine that commits is made to look harmless, and the run stops at its
    first call with exit code 2, naming the routine and the side."""
    real = effects.writes.forbidden
    monkeypatch.setattr(effects.writes, "forbidden", lambda t, e: [] if "ef_marker" in t.lower() and "commit" in
                        t.lower() else real(t, e))
    monkeypatch.setattr("sqlverify.engines.oracle.OracleEngine.allow_commit_in_procedure", True)
    code, res = _run(estate, os.path.join(str(tmp_path), "forced"), OPEN + ["--only", "ef_p_commits$"], monkeypatch)
    err = capsys.readouterr().err
    assert code == 2 and res == {}
    assert "the guard stopped the run" in err and "ef_p_commits" in err and "on the source" in err
    eng = _engine(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    try:
        r = eng.run("SELECT COUNT(*) FROM EF_MARKER")
        assert r.rows[0][0] in (1, {"dec": "1"})  # one call committed one row: the run stopped there
        eng.run("DELETE FROM EF_MARKER")
    finally:
        eng.close()
