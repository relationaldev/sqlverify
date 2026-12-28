"""Live, third round: what a routine compared by its effects showed, Oracle against PostgreSQL. Skipped unless
SQLVERIFY_TEST_ORA (a schema used for tests only: the objects named OB_... are dropped and created in it) with
SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases:
the database sqlverify_observed is dropped and created) are set; both are removed at the end.

The fixture: a package OB_DOC (its PostgreSQL port: a schema per package, the package variable a custom setting) with
a procedure that only appends to a package variable (H1: NO ERROR ON ONE SIDE IN n CALLS, the variables named) and one
that writes a table and the variable (H1: its verdict kept, with a note; H4: it differs only with ''); procedures whose
text is held in a VARCHAR2(2000) under byte semantics or built up to 32767 characters in PL/SQL (H2: text at the
declared and boundary lengths); a procedure whose NUMBER parameter became bigint (H3); and a slow function for the
Oracle read time limit (H8)."""
from __future__ import annotations

import json
import os
import time

import pytest

from live_names import pg_database
from sqlverify import cli, functions, timeouts
from sqlverify.endpoint import parse
from sqlverify.engines import connect
from sqlverify.verdicts import DIFFERENT_EFFECTS, ERROR1, NO_DIFFERENCE, NO_ERROR_ONE_SIDE

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_observed")

ORA_DDL = [
    "CREATE TABLE OB_LOG (ID NUMBER(10) PRIMARY KEY, MSG VARCHAR2(4000))",
    "INSERT INTO OB_LOG VALUES (1, 'first')",
    "INSERT INTO OB_LOG VALUES (2, 'second')",
    "CREATE TABLE OB_ITEMS (ID NUMBER(10) PRIMARY KEY, QTY NUMBER)",
    "INSERT INTO OB_ITEMS VALUES (1, 5)",
    """CREATE OR REPLACE PACKAGE OB_DOC AS
  g_doc VARCHAR2(32767);
  PROCEDURE add_num(p_n NUMBER);
  PROCEDURE add_and_log(p_id NUMBER, p_text VARCHAR2);
END;""",
    """CREATE OR REPLACE PACKAGE BODY OB_DOC AS
  PROCEDURE add_num(p_n NUMBER) IS
  BEGIN
    g_doc := g_doc || TO_CHAR(p_n) || ',';
  END;
  PROCEDURE add_and_log(p_id NUMBER, p_text VARCHAR2) IS
  BEGIN
    g_doc := g_doc || SUBSTR(p_text, 1, 100);
    UPDATE OB_LOG SET MSG = SUBSTR(p_text, 1, 100) WHERE ID = p_id;
  END;
END;""",
    """CREATE OR REPLACE PROCEDURE OB_TITLE(P_ID NUMBER, P_TITLE VARCHAR2) IS
  l_t VARCHAR2(2000);
BEGIN
  l_t := P_TITLE;
  UPDATE OB_LOG SET MSG = SUBSTR(l_t, 1, 50) WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE PROCEDURE OB_LINE(P_ID NUMBER, P_TEXT VARCHAR2) IS
  l_line VARCHAR2(32767);
BEGIN
  l_line := P_TEXT || '.';
  UPDATE OB_LOG SET MSG = SUBSTR(l_line, 1, 50) WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE PROCEDURE OB_SET_QTY(P_ID NUMBER, P_QTY NUMBER) IS
BEGIN
  UPDATE OB_ITEMS SET QTY = P_QTY WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE FUNCTION OB_SLOW RETURN NUMBER IS
  x NUMBER := 0;
BEGIN
  LOOP x := x + 1; EXIT WHEN x > 1e12; END LOOP;
  RETURN x;
END;""",
]
PG_DDL = """
CREATE SCHEMA app_ob;
CREATE SCHEMA ob_doc;
CREATE TABLE app_ob.ob_log (id numeric(10) PRIMARY KEY, msg varchar(4000));
INSERT INTO app_ob.ob_log VALUES (1, 'first'), (2, 'second');
CREATE TABLE app_ob.ob_items (id numeric(10) PRIMARY KEY, qty numeric);
INSERT INTO app_ob.ob_items VALUES (1, 5);
CREATE PROCEDURE ob_doc.add_num(p_n numeric) LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('ob_doc.g_doc', coalesce(current_setting('ob_doc.g_doc', true), '') || coalesce(p_n::text, '')
                     || ',', false);
END $$;
CREATE PROCEDURE ob_doc.add_and_log(p_id numeric, p_text varchar) LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('ob_doc.g_doc', coalesce(current_setting('ob_doc.g_doc', true), '')
                     || coalesce(substr(p_text, 1, 100), ''), false);
  UPDATE app_ob.ob_log SET msg = substr(p_text, 1, 100) WHERE id = p_id;
END $$;
CREATE PROCEDURE app_ob.ob_title(p_id numeric, p_title varchar) LANGUAGE plpgsql AS $$
DECLARE l_t varchar(2000);
BEGIN
  l_t := p_title;
  UPDATE app_ob.ob_log SET msg = substr(l_t, 1, 50) WHERE id = p_id;
END $$;
CREATE PROCEDURE app_ob.ob_line(p_id numeric, p_text varchar) LANGUAGE plpgsql AS $$
DECLARE l_line text;
BEGIN
  l_line := p_text || '.';
  UPDATE app_ob.ob_log SET msg = substr(l_line, 1, 50) WHERE id = p_id;
END $$;
CREATE PROCEDURE app_ob.ob_set_qty(p_id numeric, p_qty bigint) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_ob.ob_items SET qty = p_qty WHERE id = p_id;
END $$;
"""
ORA_NAMES = [("PACKAGE", "OB_DOC"), ("PROCEDURE", "OB_TITLE"), ("PROCEDURE", "OB_LINE"), ("PROCEDURE", "OB_SET_QTY"),
             ("FUNCTION", "OB_SLOW"), ("TABLE", "OB_LOG"), ("TABLE", "OB_ITEMS")]


def _ora():  # noqa: ANN202 (a python-oracledb connection)
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def _drop_oracle() -> None:
    import oracledb
    con = _ora()
    cur = con.cursor()
    for typ, name in ORA_NAMES:
        try:
            cur.execute("DROP %s %s%s" % (typ, name, " PURGE" if typ == "TABLE" else ""))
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
    cur.execute("SELECT object_name, object_type FROM user_objects WHERE object_name LIKE 'OB\\_%' ESCAPE '\\' "
                "AND status <> 'VALID'")
    assert cur.fetchall() == []
    con.close()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PG_DDL, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app_ob"
    _drop_oracle()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)


@pytest.fixture(scope="module")
def run(estate: str, tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, str]:
    out = str(tmp_path_factory.mktemp("observed"))
    mp = pytest.MonkeyPatch()
    mp.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    mp.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    try:
        cli.main(["--source-is-a-copy", "--target-is-a-copy",
                  "--source", ORA, "--target", estate, "--out", out, "--only", "^ob_", "--objects", "procedures",
                  "--compare-effects", "--call-timeout", "10"])
    finally:
        mp.undo()
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    return res, md


def _obj(res: dict, name: str) -> dict:
    by = {o["name"]: o for o in res["objects"]}
    assert name in by, (sorted(by), [(x["name"], x["reason"]) for x in res["left_out"]])
    return by[name]


def test_h1_a_procedure_that_only_sets_a_package_variable_is_not_no_difference(run: tuple[dict, str]) -> None:
    res, md = run
    o = _obj(res, "ob_doc.add_num")
    assert o["compared_by"] == "effects" and o["verdict"] == NO_ERROR_ONE_SIDE, (o["verdict"], o["reason"])
    assert o["package_state_written"] == {"source": ["OB_DOC.G_DOC"], "target": ["ob_doc.g_doc"]}
    assert "only errors were compared" in o["reason"] and "OB_DOC.G_DOC" in o["reason"]
    assert o["verdict_text"].startswith("NO ERROR ON ONE SIDE IN ") and o["verdict_text"] in md
    assert res["summary"]["no_error_one_side"] >= 1
    assert "Routines `NO ERROR ON ONE SIDE IN n CALLS`" in md


def test_h1_h4_a_procedure_that_writes_a_table_and_a_variable(run: tuple[dict, str]) -> None:
    res, _ = run
    o = _obj(res, "ob_doc.add_and_log")
    # Oracle reads '' as NULL: the row's MSG is NULL there and '' on PostgreSQL, only in the calls passing ''
    assert o["verdict"] == DIFFERENT_EFFECTS, o["reason"]
    assert o["differs_only_with_empty_string"] is True
    assert "only calls that pass an empty string differ" in o["reason"]
    assert "the package variables it sets are not compared (source OB_DOC.G_DOC; target ob_doc.g_doc)" in o["reason"]
    assert any(n.startswith("package variables set, not compared") for n in o["notes"])
    assert res["summary"]["differ_only_with_empty_string"] >= 1


def test_h2_text_at_the_declared_size_in_bytes(run: tuple[dict, str]) -> None:
    res, md = run
    o = _obj(res, "ob_title")
    # the calls passing '' differ too (Oracle stores NULL, PostgreSQL ''): DIFFERENT EFFECTS, with the error below
    assert o["verdict"] in (DIFFERENT_EFFECTS, ERROR1), o["reason"]
    long_calls = [c for c in o["calls"] if c["values_from"] == functions.ORIGIN_LENGTH]
    two = [c for c in long_calls if "'é' x 1001" in c["values"]]
    assert two and two[0]["outcome"] == "error_source" and "ORA-06502" in two[0]["source"]["error"]
    assert any("'a' x 2001" in c["values"] and c["outcome"] == "error_both" for c in long_calls)
    assert "'é' x 1001" in md and "é" * 200 not in md and "a" * 2000 not in md


def test_h2_the_32767_boundary_through_the_plsql_call_path(run: tuple[dict, str]) -> None:
    res, md = run
    o = _obj(res, "ob_line")
    assert o["verdict"] in (DIFFERENT_EFFECTS, ERROR1), o["reason"]
    c = [c for c in o["calls"] if "'a' x 32767" in c["values"]][0]
    assert c["outcome"] == "error_source" and "ORA-06502" in c["source"]["error"]
    assert "('a' x 32767)" in c["source_sql"] and len(c["source_sql"]) < 400
    not_carried = [c for c in o["calls"] if c["outcome"] == "not_fit"]
    assert any("more than a PL/SQL block carries (32767 bytes)" in x["why"] for c in not_carried
               for x in c["not_fit"])
    assert "a" * 32767 not in json.dumps(res) and "a" * 4000 not in md


def test_h3_a_parameter_narrowed_by_the_port_is_noted_for_procedures(run: tuple[dict, str]) -> None:
    res, _ = run
    o = _obj(res, "ob_set_qty")
    assert o["verdict"] == NO_DIFFERENCE and o["compared_by"] == "effects", o["reason"]
    assert o["narrowed"] and o["narrowed"][0]["parameter"].lower() == "p_qty", o.get("narrowed")
    # the calls not made: those the port's narrowed parameter refuses, and (0.3.0) those whose number the source's own
    # NUMBER cannot hold (1E126, 1E-131: no value of the routine's domain)
    beyond = [c for c in o["calls"] if c["outcome"] == "not_fit" and any(
        x["side"] == "source" and "than the source's number type holds" in x["why"] for x in c["not_fit"])]
    assert o["outcomes"].get("not_fit", 0) == o["narrowed"][0]["calls_not_made"] + len(beyond), (
        o["outcomes"], o["narrowed"], len(beyond))
    assert any(x["function"] == "ob_set_qty" for x in res["narrowed_parameters"])


def test_h8_the_statement_time_limit_holds_an_oracle_read_and_keeps_the_session(estate: str) -> None:
    eng = connect(parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD"))
    try:
        sid = "SELECT SYS_CONTEXT('USERENV', 'SID') || '/' || SYS_CONTEXT('USERENV', 'SESSIONID') FROM dual"
        before = eng.run(sid).rows
        eng.statement_timeout_s = 2
        t0 = time.time()
        r = eng.run("SELECT OB_SLOW FROM dual")
        assert timeouts.ran_out_of_time(r.limit) and time.time() - t0 < 10, r
        assert eng.run(sid).rows == before  # the same session: no reconnect after a time limit
        assert eng.run("SELECT 1 FROM dual").rows == [[{"dec": "1"}]]
    finally:
        eng.close()
