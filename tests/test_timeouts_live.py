"""Live: a routine whose calls keep running out of time does not hold up the run (`timeouts`), Oracle against
PostgreSQL. Skipped unless SQLVERIFY_TEST_ORA (a schema used for tests only: the objects named TO_... are dropped and
created in it) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may
create databases: the database sqlverify_timeouts is dropped and created) are set; both are removed at the end.

The fixture: a table TO_WINDOWS, a function TO_WINDOW_SUM(p_win) and a procedure TO_SET_WINDOW(p_id, p_win) that
loop (Oracle) or sleep (PostgreSQL) far longer than the call timeout when p_win is above 100000, as the tool's large
values are (1000000, 2147483647), and answer at once otherwise. With --call-timeout 2 each is stopped after 3 calls ran
out of time, judged on the calls made, and the run ends in seconds; a timed-out call leaves both sessions usable for
the next call, and in effects mode leaves no change behind."""
from __future__ import annotations

import json
import logging
import os
import time

import pytest

from live_names import edges_rule, only_edges_set_aside, pg_database
from sqlverify import capture, cli, timeouts
from sqlverify.endpoint import parse
from sqlverify.engines import connect
from sqlverify.verdicts import NO_DIFFERENCE

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_timeouts")
TIMEOUT = 2
SLOW_ABOVE = 100000

ORA_DDL = [
    "CREATE TABLE TO_WINDOWS (ID NUMBER(10) PRIMARY KEY, WIN NUMBER(12), TOTAL NUMBER(14))",
    "INSERT INTO TO_WINDOWS VALUES (1, 3, 0)",
    "INSERT INTO TO_WINDOWS VALUES (2, 10, 0)",
    "INSERT INTO TO_WINDOWS VALUES (3, 25, 0)",
    """CREATE OR REPLACE FUNCTION TO_WINDOW_SUM(P_WIN NUMBER) RETURN NUMBER IS
  x NUMBER := 0;
BEGIN
  IF P_WIN > %d THEN
    LOOP x := x + 1; EXIT WHEN x > 1e12; END LOOP;
  END IF;
  RETURN NVL(P_WIN, 0) * 2;
END;""" % SLOW_ABOVE,
    """CREATE OR REPLACE PROCEDURE TO_SET_WINDOW(P_ID NUMBER, P_WIN NUMBER) IS
  x NUMBER := 0;
BEGIN
  UPDATE TO_WINDOWS SET TOTAL = TOTAL + NVL(P_WIN, 0) WHERE ID = P_ID;
  IF P_WIN > %d THEN
    LOOP x := x + 1; EXIT WHEN x > 1e12; END LOOP;
  END IF;
END;""" % SLOW_ABOVE,
]
PG_DDL = """
CREATE SCHEMA app_to;
CREATE TABLE app_to.to_windows (id numeric(10) PRIMARY KEY, win numeric(12), total numeric(14));
INSERT INTO app_to.to_windows VALUES (1, 3, 0), (2, 10, 0), (3, 25, 0);
CREATE FUNCTION app_to.to_window_sum(p_win numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN
  IF p_win > %(slow)d THEN PERFORM pg_sleep(600); END IF;
  RETURN coalesce(p_win, 0) * 2;
END $$;
CREATE PROCEDURE app_to.to_set_window(p_id numeric, p_win numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_to.to_windows SET total = total + coalesce(p_win, 0) WHERE id = p_id;
  IF p_win > %(slow)d THEN PERFORM pg_sleep(600); END IF;
END $$;
""" % {"slow": SLOW_ABOVE}


def _ora():  # noqa: ANN202 (a python-oracledb connection)
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def _drop_oracle() -> None:
    import oracledb
    con = _ora()
    cur = con.cursor()
    for st in ("DROP TABLE TO_WINDOWS PURGE", "DROP FUNCTION TO_WINDOW_SUM", "DROP PROCEDURE TO_SET_WINDOW"):
        try:
            cur.execute(st)
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


def _pg(sql: str, database: str | None = None) -> list:
    import psycopg
    ep = parse(PG, "SQLVERIFY_TEST_PG_PASSWORD")
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=database or ep.database or "postgres", autocommit=True) as c:
        cur = c.execute(sql)
        return cur.fetchall() if cur.description else []


@pytest.fixture(scope="module")
def estate() -> str:
    _drop_oracle()
    con = _ora()
    cur = con.cursor()
    for st in ORA_DDL:
        cur.execute(st)
    con.commit()
    cur.execute("SELECT object_name FROM user_objects WHERE object_name LIKE 'TO\\_%' ESCAPE '\\' "
                "AND status <> 'VALID'")
    assert cur.fetchall() == []
    con.close()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PG_DDL, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app_to"
    _drop_oracle()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)


def _run(target: str, out: str, extra: list, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict, str, float]:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    t0 = time.time()
    code = cli.main(["--source", ORA, "--target", target, "--out", out, "--only", "^to_", "--call-timeout",
                     str(TIMEOUT), "--verbose"] + extra + edges_rule(os.path.join(out, "rule")))
    took = time.time() - t0
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    only_edges_set_aside(res)
    return code, res, md, took


def _rows() -> tuple[list, list]:
    con = _ora()
    cur = con.cursor()
    cur.execute("SELECT ID, WIN, TOTAL FROM TO_WINDOWS ORDER BY ID")
    ora = [[int(x) for x in r] for r in cur.fetchall()]
    con.close()
    pg = [[int(x) for x in r] for r in _pg("SELECT id, win, total FROM app_to.to_windows ORDER BY id", DATABASE)]
    return ora, pg


def test_a_scalar_function_is_stopped_after_three_time_limits(estate: str, tmp_path: os.PathLike,
                                                              monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="sqlverify")
    code, res, md, took = _run(estate, str(tmp_path), ["--objects", "functions"], monkeypatch)
    assert code == 0, res.get("summary")
    o = [x for x in res["objects"] if x["name"] == "to_window_sum"][0]
    f = o[timeouts.FIELD]
    assert f["timed_out"] == timeouts.TIMEOUTS_TO_STOP and f["call_timeout_s"] == TIMEOUT and f["calls"] > 0
    assert o["outcomes"][timeouts.NOT_MADE] == f["calls"]
    # judged on the calls made: the values of the data (3, 10, 25) among them, made before the stop
    assert o["verdict"] == NO_DIFFERENCE and o["n"] >= 3
    made = [c for c in o["calls"] if c["outcome"] == "same"]
    assert {c["values_from"] for c in made} >= {"from the data"}
    assert all(float(c["values"][0]["dec"]) <= SLOW_ABOVE for c in made if c["values"][0] is not None)
    assert "were not made: 3 calls ran out of time (--call-timeout 2 s), so no further call was made" in o["reason"]
    assert res["summary"]["routines_stopped_time_limit"] == 1
    assert res["summary"]["calls_not_made_time_limit"] == f["calls"]
    assert "Routines stopped early because their calls ran out of time" in md
    assert "not made (3 calls ran out of time (--call-timeout 2 s), so no further call was made: outcome " \
           "not_made_time_limit)" in md
    assert any("function=to_window_sum" in r.getMessage() and "stopped=after 3 time limits" in r.getMessage()
               for r in caplog.records)
    # 3 time limits of 2 s and a few quick calls; without the rule every slow call would wait 2 s on each side
    assert took < 60, took


def test_a_procedure_compared_by_effects_is_stopped_and_leaves_nothing_behind(
        estate: str, tmp_path: os.PathLike, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _rows()
    code, res, md, took = _run(estate, str(tmp_path), ["--objects", "procedures", "--compare-effects",
                                                       "--source-is-a-copy"], monkeypatch)
    assert code == 0, res.get("summary")
    o = [x for x in res["objects"] if x["name"] == "to_set_window"][0]
    assert o["compared_by"] == "effects"
    assert o["calls_made"] == o["runs"]  # statements sent: one per side and pass, as for functions and triggers
    f = o[timeouts.FIELD]
    assert f["timed_out"] == timeouts.TIMEOUTS_TO_STOP and f["calls"] > 0
    assert o["verdict"] == NO_DIFFERENCE and o["compared_by"] == "effects" and o["n"] >= 1, o["reason"]
    assert "were not made: 3 calls ran out of time (--call-timeout 2 s)" in o["reason"]
    # the calls made first are spread over the sources of their values: the data's among them
    assert any(c["outcome"] == "same" and c["values_from"] == "from the data" for c in o["calls"])
    assert res["summary"]["routines_stopped_time_limit"] == 1
    assert "### to_set_window (procedure): NO DIFFERENCE IN" in md and "outcome not_made_time_limit)" in md
    assert _rows() == before  # every call rolled back, the timed-out ones too
    assert res["tables_after_calls"]["changed"] == []
    assert took < 90, took


def test_a_timed_out_call_leaves_both_sessions_usable(estate: str) -> None:
    ora_user = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD").user.upper()
    sides = ((ORA, "SQLVERIFY_TEST_ORA_PASSWORD", "SELECT TO_WINDOW_SUM(%d) FROM dual", "BEGIN TO_SET_WINDOW(1, %d); END;",
              capture.TableSpec(("t", "to_windows"), ora_user, "TO_WINDOWS", ["ID"])),
             (estate.split("?")[0], "SQLVERIFY_TEST_PG_PASSWORD", "SELECT app_to.to_window_sum(%d)",
              "CALL app_to.to_set_window(1, %d)", capture.TableSpec(("t", "to_windows"), "app_to", "to_windows",
                                                                    ["id"])))
    for url, env, fn, proc, table in sides:
        eng = connect(parse(url, env))
        try:
            for _ in range(2):  # a call that runs out of time, then one that answers, on the same session
                r = eng.run_rolled_back(fn % 1000000, TIMEOUT)
                assert timeouts.ran_out_of_time(r.limit), (url, r.error)
                assert eng.run_rolled_back(fn % 5, TIMEOUT).rows == [[{"dec": "10"}]], url
            # effects mode: a run that runs out of time (its update made before the loop) leaves no change and does
            # not trip the guard; the next run on the same session sees its own update only
            cap = capture.Capturer(eng, "source", TIMEOUT, 1000, True)
            for v in (1000000, 7, 1000000, 7):
                def action(v: int = v) -> tuple[str, dict]:
                    x = eng.effects_exec(proc % v)
                    return proc % v, ({"kind": "limit", "limit": x.limit} if x.limit else
                                      {"kind": "error", "error": x.error} if x.error else
                                      {"kind": "value", "outputs": {}})
                got = cap.run("procedure to_set_window(%d)" % v, action, [table])
                if v > SLOW_ABOVE:
                    assert timeouts.ran_out_of_time(got.outcome) and got.changes == {}, (url, got)
                else:
                    assert got.outcome["kind"] == "value" and len(got.changes[table.key].updated) == 1, (url, got)
        finally:
            eng.close()
    assert _rows()[0] == _rows()[1] == [[1, 3, 0], [2, 10, 0], [3, 25, 0]]
