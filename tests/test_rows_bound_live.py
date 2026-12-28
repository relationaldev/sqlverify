"""Live: a routine that returns rows is never read without bound (`engines.base.MAX_CALL_ROWS`), Oracle against
PostgreSQL. Skipped unless SQLVERIFY_TEST_ORA (a schema used for tests only: the objects named RB_... are dropped and
created in it) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may
create databases: the database sqlverify_rows is dropped and created) are set; both are removed at the end.

The fixture: functions that return as many rows as their argument says (an Oracle pipelined function, a PostgreSQL
set-returning function; a cursor over such rows on both sides), one whose port returns at most 30 rows, and one whose
port makes all its rows before the first comes back (PL/pgSQL RETURN NEXT). The tool's values include 1000000 and
2147483647. The bound is patched down to 50 rows for the run, so the test runs in seconds: a side that returns more is
"more than 50 rows", both sides over is not compared (outcome too_many_rows), one side over is a difference in the
number of rows; the run ends, and the next call on the same sessions works."""
from __future__ import annotations

import json
import logging
import os
import time

import pytest

from live_names import edges_rule, only_edges_set_aside, pg_database
from sqlverify import cli, effects, report, timeouts
from sqlverify.endpoint import parse
from sqlverify.engines import base, connect, oracle, postgres
from sqlverify.verdicts import CANNOT, DIFFERENT, NO_DIFFERENCE

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_rows")
LIMIT = 50
TIMEOUT = 3

ORA_DDL = [
    "CREATE OR REPLACE TYPE RB_NUM_TAB AS TABLE OF NUMBER",
    """CREATE OR REPLACE FUNCTION RB_MAKE_ROWS(P_N NUMBER) RETURN RB_NUM_TAB PIPELINED IS
BEGIN
  FOR i IN 1 .. LEAST(FLOOR(NVL(P_N, 0)), 2147483647) LOOP PIPE ROW(i); END LOOP;
  RETURN;
END;""",
    """CREATE OR REPLACE FUNCTION RB_FEW_ROWS(P_N NUMBER) RETURN RB_NUM_TAB PIPELINED IS
BEGIN
  FOR i IN 1 .. LEAST(FLOOR(NVL(P_N, 0)), 2147483647) LOOP PIPE ROW(i); END LOOP;
  RETURN;
END;""",
    """CREATE OR REPLACE FUNCTION RB_CUR_ROWS(P_N NUMBER) RETURN SYS_REFCURSOR IS
  c SYS_REFCURSOR;
BEGIN
  OPEN c FOR SELECT COLUMN_VALUE AS N FROM TABLE(RB_MAKE_ROWS(P_N));
  RETURN c;
END;""",
]
PG_DDL = """
CREATE SCHEMA app_rb;
CREATE FUNCTION app_rb.rb_make_rows(p_n numeric) RETURNS SETOF numeric LANGUAGE sql STABLE AS
  'SELECT generate_series(1::numeric, least(floor(coalesce(p_n, 0)), 2147483647))';
CREATE FUNCTION app_rb.rb_few_rows(p_n numeric) RETURNS SETOF numeric LANGUAGE sql STABLE AS
  'SELECT generate_series(1::numeric, least(floor(coalesce(p_n, 0)), 30))';
CREATE FUNCTION app_rb.rb_cur_rows(p_n numeric) RETURNS refcursor LANGUAGE plpgsql AS $$
DECLARE c refcursor;
BEGIN
  OPEN c FOR SELECT generate_series(1::numeric, least(floor(coalesce(p_n, 0)), 2147483647)) AS n;
  RETURN c;
END $$;
CREATE FUNCTION app_rb.rb_slow_rows(p_n numeric) RETURNS SETOF numeric LANGUAGE plpgsql AS $$
BEGIN
  FOR i IN 1 .. least(floor(coalesce(p_n, 0)), 2147483647) LOOP RETURN NEXT i; END LOOP;
END $$;
"""
ORA_SLOW = """CREATE OR REPLACE FUNCTION RB_SLOW_ROWS(P_N NUMBER) RETURN RB_NUM_TAB PIPELINED IS
BEGIN
  FOR i IN 1 .. LEAST(FLOOR(NVL(P_N, 0)), 2147483647) LOOP PIPE ROW(i); END LOOP;
  RETURN;
END;"""
NAMES = [("FUNCTION", "RB_MAKE_ROWS"), ("FUNCTION", "RB_FEW_ROWS"), ("FUNCTION", "RB_CUR_ROWS"),
         ("FUNCTION", "RB_SLOW_ROWS"), ("TYPE", "RB_NUM_TAB")]


def _ora():  # noqa: ANN202 (a python-oracledb connection)
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def _drop_oracle() -> None:
    import oracledb
    con = _ora()
    cur = con.cursor()
    for typ, name in NAMES:
        try:
            cur.execute("DROP %s %s%s" % (typ, name, " FORCE" if typ == "TYPE" else ""))
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


def _pg(sql: str, database: str | None = None) -> None:
    import psycopg
    ep = parse(PG, "SQLVERIFY_TEST_PG_PASSWORD")
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=database or ep.database or "postgres", autocommit=True) as c:
        c.execute(sql)


@pytest.fixture(scope="module")
def estate() -> str:
    _drop_oracle()
    con = _ora()
    cur = con.cursor()
    for st in ORA_DDL + [ORA_SLOW]:
        cur.execute(st)
    cur.execute("SELECT object_name FROM user_objects WHERE object_name LIKE 'RB\\_%' ESCAPE '\\' "
                "AND status <> 'VALID'")
    assert cur.fetchall() == []
    con.close()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PG_DDL, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app_rb"
    _drop_oracle()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)


@pytest.fixture
def small_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    for mod in (base, oracle, postgres, effects, report):
        monkeypatch.setattr(mod, "MAX_CALL_ROWS", LIMIT)


def test_rows_are_read_with_a_bound_and_the_run_ends(estate: str, small_bound: None, tmp_path: os.PathLike,
                                                     monkeypatch: pytest.MonkeyPatch,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="sqlverify")
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    out = str(tmp_path)
    t0 = time.time()
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", estate, "--out", out, "--only", "^rb_", "--objects", "functions",
                     "--call-timeout", str(TIMEOUT), "--verbose"] + edges_rule(os.path.join(out, "rule")))
    took = time.time() - t0
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    assert code == 1, res["summary"]
    only_edges_set_aside(res)
    by = {o["name"]: o for o in res["objects"]}
    assert set(by) >= {"rb_make_rows", "rb_few_rows", "rb_cur_rows", "rb_slow_rows"}, (sorted(by), res["left_out"])
    over = "more than %d rows" % LIMIT

    # both sides over the bound: not compared, listed, counted; the calls under it compared
    mk = by["rb_make_rows"]
    assert mk["compared_by"] == "rows" and mk["verdict"] == NO_DIFFERENCE, mk["reason"]
    assert mk["outcomes"][effects.TOO_MANY_ROWS] >= 2 and mk["outcomes"]["same"] >= 3
    assert mk[effects.TOO_MANY_FIELD] == {"calls": mk["outcomes"][effects.TOO_MANY_ROWS], "max_rows": LIMIT,
                                          "why": "both sides returned %s, more than the tool reads of one call: not "
                                                 "compared" % over}
    big = [c for c in mk["calls"] if c["values"][0] == {"dec": "2147483647"}][0]
    assert big["outcome"] == effects.TOO_MANY_ROWS and big["source"]["return (rows)"] == over == \
        big["target"]["return (rows)"]
    assert ("more not compared: both sides returned %s" % over) in mk["reason"]
    assert res["summary"]["calls_not_compared_too_many_rows"] >= mk[effects.TOO_MANY_FIELD]["calls"]
    assert "outcome too_many_rows)" in md and "Calls of routines that return rows not compared" in md
    assert any("function=rb_make_rows" in r.getMessage() and "too_many_rows=" in r.getMessage()
               for r in caplog.records)

    # one side over, the other under: a difference in the number of rows, with both counts
    fw = by["rb_few_rows"]
    assert fw["verdict"] == DIFFERENT, fw["reason"]
    diffs = [d for c in fw["calls"] for d in c.get("differences", []) if d["what"] == "the number of returned rows"]
    assert {"what": "the number of returned rows", "name": "return", "source": over, "target": "30 rows"} in diffs
    assert "the number of returned rows (return): source %s, target 30 rows" % over in md

    # a cursor handed back is read with the same bound (Oracle REF CURSOR, PostgreSQL refcursor)
    cu = by["rb_cur_rows"]
    assert cu["outcomes"].get(effects.TOO_MANY_ROWS, 0) >= 2 and cu["verdict"] == NO_DIFFERENCE, cu["reason"]

    # the PL/pgSQL port makes all its rows before the first comes back: the time limit stops it, and counts
    sl = by["rb_slow_rows"]
    assert sl["outcomes"].get("limit", 0) >= 1, sl["outcomes"]
    assert sl["verdict"] in (NO_DIFFERENCE, CANNOT), sl["reason"]
    assert took < 120, took


def test_the_next_call_works_after_a_bounded_read(estate: str) -> None:
    sides = ((ORA, "SQLVERIFY_TEST_ORA_PASSWORD", "SELECT * FROM TABLE(RB_MAKE_ROWS(%d))"),
             (estate.split("?")[0], "SQLVERIFY_TEST_PG_PASSWORD", "SELECT * FROM app_rb.rb_make_rows(%d)"),
             (estate.split("?")[0], "SQLVERIFY_TEST_PG_PASSWORD", "SELECT * FROM app_rb.rb_slow_rows(%d)"))
    for url, env, sql in sides:
        eng = connect(parse(url, env))
        try:
            for _ in range(2):
                t0 = time.time()
                # no FETCH FIRST in the statement: the bound of the read itself holds
                r = eng.run_rows_rolled_back(sql % 2147483647, TIMEOUT, LIMIT)
                assert time.time() - t0 < TIMEOUT + 10, (url, sql)
                if "slow" in sql:
                    assert timeouts.ran_out_of_time(r.limit) and "(%d s)" % TIMEOUT in r.limit, (url, r)
                else:
                    assert r.too_many == LIMIT and r.rows == [] and not r.error, (url, r)
                r2 = eng.run_rows_rolled_back(sql % 3, TIMEOUT, LIMIT)
                assert r2.ok and r2.too_many == 0 and len(r2.rows) == 3, (url, r2)
                assert eng.run_rolled_back("SELECT 1 FROM dual" if eng.engine == "oracle" else "SELECT 1",
                                           TIMEOUT).ok
        finally:
            eng.close()
