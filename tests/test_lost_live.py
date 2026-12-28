"""Live, H9: a call after which the server closed the connection, Oracle against PostgreSQL. Skipped unless
SQLVERIFY_TEST_ORA (a schema used for tests only: the objects named LC_... are dropped and created in it) with
SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases:
the database sqlverify_lost is dropped and created) are set; both are removed at the end.

On PostgreSQL the port ends its own session during the call (pg_terminate_backend(pg_backend_pid()), through an operator
of a schema the run does not read; the tool would never call such a routine, so the test hides the operator from it) for
a NULL argument: always (lc_add, lc_f, lc_both) or only the first time (lc_once, by a sequence, which no rollback
undoes). On Oracle a user may not end its own session without a privilege, so the session's end is made at the driver level: for
LC_BOTH with a NULL argument the tool's call runs (its INSERT made inside the transaction) and then the session's
connection is closed with the transaction still open, which ends the session on the server as a lost connection does;
the call reports the lost connection as the driver would (DPY-4011). Both sides then show that nothing of a lost call
remains: the server rolled the dead session's transaction back."""
from __future__ import annotations

import json
import os

import pytest

from live_names import edges_rule, only_edges_set_aside, pg_database
from sqlverify import cli
from sqlverify.endpoint import parse
from sqlverify.engines.oracle import OracleEngine
from sqlverify.engines.postgres import PostgresEngine
from sqlverify.verdicts import ERROR1, NO_DIFFERENCE

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_lost")
LOST_TWICE = "the server closed the connection during the call, twice (the second time in a new session)"

ORA_DDL = [
    "CREATE TABLE LC_T (ID NUMBER(10) PRIMARY KEY, N NUMBER)",
    "INSERT INTO LC_T VALUES (1, 1)",
    "CREATE OR REPLACE PROCEDURE LC_ADD(P_N NUMBER) IS BEGIN INSERT INTO LC_T VALUES (2, P_N); END;",
    "CREATE OR REPLACE PROCEDURE LC_ONCE(P_N NUMBER) IS BEGIN INSERT INTO LC_T VALUES (3, P_N); END;",
    "CREATE OR REPLACE PROCEDURE LC_BOTH(P_N NUMBER) IS BEGIN INSERT INTO LC_T VALUES (4, P_N); END;",
    "CREATE OR REPLACE FUNCTION LC_F(P_N NUMBER) RETURN NUMBER IS BEGIN RETURN NVL(P_N, 0) * 2; END;",
]
PG_DDL = """
CREATE SCHEMA app_lc;
CREATE SCHEMA lc_x;
CREATE FUNCTION lc_x.end_session(p numeric) RETURNS boolean LANGUAGE sql AS 'SELECT pg_terminate_backend(pg_backend_pid())';
CREATE OPERATOR lc_x.!! (FUNCTION = lc_x.end_session, RIGHTARG = numeric);  -- the test hides it: `_hidden`
CREATE TABLE app_lc.lc_t (id numeric(10) PRIMARY KEY, n numeric);
INSERT INTO app_lc.lc_t VALUES (1, 1);
CREATE SEQUENCE app_lc.lc_once_seq;
CREATE PROCEDURE app_lc.lc_add(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_lc.lc_t VALUES (2, p_n);
  IF p_n IS NULL THEN PERFORM OPERATOR(lc_x.!!) 1.0; END IF;
END $$;
CREATE PROCEDURE app_lc.lc_once(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_lc.lc_t VALUES (3, p_n);
  IF p_n IS NULL THEN
    IF nextval('app_lc.lc_once_seq') = 1 THEN PERFORM OPERATOR(lc_x.!!) 1.0; END IF;
  END IF;
END $$;
CREATE PROCEDURE app_lc.lc_both(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_lc.lc_t VALUES (4, p_n);
  IF p_n IS NULL THEN PERFORM OPERATOR(lc_x.!!) 1.0; END IF;
END $$;
CREATE FUNCTION app_lc.lc_f(p_n numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN
  IF p_n IS NULL THEN PERFORM OPERATOR(lc_x.!!) 1.0; END IF;
  RETURN coalesce(p_n, 0) * 2;
END $$;
"""


def _ora():  # noqa: ANN202 (a python-oracledb connection)
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def _drop_oracle() -> None:
    import oracledb
    con = _ora()
    cur = con.cursor()
    for st in ("DROP TABLE LC_T PURGE", "DROP PROCEDURE LC_ADD", "DROP PROCEDURE LC_ONCE", "DROP PROCEDURE LC_BOTH",
               "DROP FUNCTION LC_F"):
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
    con.close()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PG_DDL, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app_lc"
    _drop_oracle()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)


@pytest.fixture
def oracle_session_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """LC_BOTH with a NULL argument: the call runs, then the session's connection is closed with its transaction open
    (the session ends on the server), reported as the driver reports a connection the server closed."""
    orig = OracleEngine.call_block

    def call_block(self: OracleEngine, fn, params, values, returns):  # noqa: ANN001, ANN202
        if fn.name.upper() == "LC_BOTH" and values and values[0] is None:
            text, _ = orig(self, fn, params, values, returns)
            self.con.close()
            return text, {"kind": "limit", "limit": "connection lost: DPY-4011: the database closed the connection "
                                                     "(simulated: the session's connection closed during the call)"}
        return orig(self, fn, params, values, returns)
    monkeypatch.setattr(OracleEngine, "call_block", call_block)
    # on PostgreSQL the routines that end the session are called here on purpose: what the operator runs stays unread
    monkeypatch.setattr(PostgresEngine, "_hidden", lambda self, cat, sin: None)


def test_a_call_that_loses_the_connection_on_one_side(estate: str, oracle_session_ends: None, tmp_path: os.PathLike,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    monkeypatch.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    out = str(tmp_path)
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", estate, "--out", out, "--only", "^lc_", "--objects",
                     "functions,procedures", "--compare-effects", "--call-timeout", "10"] +
                    edges_rule(os.path.join(out, "rule")))
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    only_edges_set_aside(res)
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    assert code == 1, res["summary"]
    by = {o["name"]: o for o in res["objects"]}
    assert set(by) >= {"lc_add", "lc_once", "lc_both", "lc_f"}, (sorted(by), res["left_out"])

    # lost twice on the target, completed on the source: an error on one side, in the evidence
    for name in ("lc_add", "lc_f"):
        o = by[name]
        assert o["verdict"] == ERROR1, (name, o["reason"])
        assert ("e.g. the target: " + LOST_TWICE) in o["reason"], o["reason"]
        ev = o["evidence"]["one_sided_errors"][0]
        assert ev["values"] == [None] and LOST_TWICE in json.dumps(ev["target"])
        assert "terminating connection" in json.dumps(ev["target"])  # the driver's message
    assert LOST_TWICE in md

    # lost only the first time: the second try's result is used, with a note
    o = by["lc_once"]
    assert o["verdict"] == NO_DIFFERENCE and o["compared_by"] == "effects", o["reason"]
    c = [x for x in o["calls"] if x["values"] == [None]][0]
    assert c["outcome"] == "same" and "the first try on the target lost its connection" in c["note"]

    # lost twice on both sides (Oracle: the session ended at the driver level): an error on both sides
    o = by["lc_both"]
    c = [x for x in o["calls"] if x["values"] == [None]][0]
    assert c["outcome"] == "error_both", c
    assert LOST_TWICE in c["source"]["error"] and LOST_TWICE in c["target"]["error"]

    # nothing of a lost call remains on either side: the servers rolled the dead sessions back
    con = _ora()
    cur = con.cursor()
    cur.execute("SELECT ID, N FROM LC_T ORDER BY ID")
    assert [[int(x) for x in r] for r in cur.fetchall()] == [[1, 1]]
    con.close()
    assert [[int(x) for x in r] for r in _pg("SELECT id, n FROM app_lc.lc_t ORDER BY id", DATABASE)] == [[1, 1]]
    assert res["tables_after_calls"]["changed"] == []
