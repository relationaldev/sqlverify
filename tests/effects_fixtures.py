"""Loading the phase 3 fixtures (tests/fixtures/oracle_effects.sql and postgres_effects.sql) for the live tests, and
hashes of every table's rows and the sequences' states (to show that a run left the copy as it was)."""
from __future__ import annotations

import hashlib
import os
import re

from sqlverify.endpoint import parse
from live_names import pg_database

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
ORA_TABLES = ["EF_ORDER_LINES", "EF_ORDERS", "EF_AUDIT_LOG", "EF_CUSTOMERS", "EF_MARKER", "EF_BIG_T", "EF_AUTO_T"]
ORA_OTHER = [("PACKAGE", "EF_PKG_ORD"), ("SEQUENCE", "EF_ORD_SEQ"), ("SEQUENCE", "EF_AUD_SEQ"), ("TYPE", "EF_NUM_TAB"),
             ("TYPE", "EF_NUM_ROW")]
ORA_ROUTINES = ["EF_ADD_ORDER", "EF_ADD_ORDER2", "EF_SET_CREDIT", "EF_CLOSE_CUSTOMER", "EF_LOG_NOTE", "EF_RENAME_CUSTOMER",
                "EF_CUSTOMER_ORDERS", "EF_CUSTOMER_ORDERS2", "EF_CHECK_AMOUNT", "EF_ARCHIVE_ORDER", "EF_TOUCH_BIG", "EF_P_COMMITS",
                "EF_P_CALLS_COMMITTER", "EF_P_TRUNCATES", "EF_P_JOB", "EF_P_AUTONOMOUS", "EF_P_AUTO_TRIGGER", "EF_ONLY_ON_ORACLE"]
ORA_FUNCTIONS = ["EF_BUMP_CREDIT", "EF_NAME_PARTS", "EF_LONG_TEXT", "EF_SQUARES", "EF_CUBES"]
PG_DATABASE = pg_database("sqlverify_effects")


def oracle_connect(url: str, password_env: str):  # noqa: ANN201 (a python-oracledb connection)
    import oracledb
    oracledb.defaults.fetch_decimals = True  # as the tool reads (the hashes must not depend on who connected first)
    oracledb.defaults.fetch_lobs = False
    ep = parse(url, password_env)
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def drop_oracle(url: str, password_env: str) -> None:
    """Drop the fixture's objects (all named EF_...) in the schema: the other live tests read the whole schema."""
    import oracledb
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    drops = ["DROP TABLE %s CASCADE CONSTRAINTS PURGE" % t for t in ORA_TABLES] + \
        ["DROP %s %s%s" % (typ, n, " FORCE" if typ == "TYPE" else "") for typ, n in ORA_OTHER] + \
        ["DROP PROCEDURE %s" % n for n in ORA_ROUTINES] + ["DROP FUNCTION %s" % n for n in ORA_FUNCTIONS]
    for st in drops:
        try:
            cur.execute(st)
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


def drop_postgres(url: str, password_env: str) -> None:
    import psycopg
    ep = parse(url, password_env)
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=ep.database or "postgres", autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS %s WITH (FORCE)" % PG_DATABASE)


def load_oracle(url: str, password_env: str) -> None:
    """Drop the fixture's objects in the schema, then create them."""
    drop_oracle(url, password_env)
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    text = open(os.path.join(FIX, "oracle_effects.sql"), encoding="utf-8").read()
    for st in re.split(r"(?m)^/\s*$", text):
        st = "\n".join(l for l in st.splitlines() if not l.startswith("-- ")).strip()
        if st:
            cur.execute(st)
    con.commit()
    cur.execute("SELECT object_name, object_type FROM user_objects WHERE status <> 'VALID'")
    bad = cur.fetchall()
    con.close()
    assert not bad, bad


def load_postgres(url: str, password_env: str) -> str:
    """A new database holding the port; returns its URL with the schema app3."""
    import psycopg
    ep = parse(url, password_env)
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=ep.database or "postgres", autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS %s WITH (FORCE)" % PG_DATABASE)
        c.execute("CREATE DATABASE %s" % PG_DATABASE)
    text = open(os.path.join(FIX, "postgres_effects.sql"), encoding="utf-8").read()
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password, dbname=PG_DATABASE,
                         autocommit=True) as c:
        c.execute(text)
    return "postgresql://%s@%s:%d/%s?schema=app3" % (ep.user, ep.host, ep.port, PG_DATABASE)


def oracle_state(url: str, password_env: str) -> dict:
    """Per table, a hash of its rows (sorted); per sequence, LAST_NUMBER."""
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    out = {}
    for t in ORA_TABLES:
        cur.execute("SELECT * FROM %s" % t)
        out[t.lower()] = _hash(cur.fetchall())
    cur.execute("SELECT sequence_name, last_number FROM user_sequences WHERE sequence_name IN ('EF_ORD_SEQ', 'EF_AUD_SEQ')")
    for n, v in cur.fetchall():
        out["seq " + n.lower()] = int(v)
    con.close()
    return out


def postgres_state(url: str, password_env: str) -> dict:
    import psycopg
    ep = parse(url, password_env)
    out = {}
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password, dbname=PG_DATABASE,
                         autocommit=True) as c:
        for t in [x.lower() for x in ORA_TABLES]:
            out[t] = _hash(c.execute("SELECT * FROM app3.%s" % t).fetchall())
        for n, v in c.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'app3'"):
            out["seq " + n] = v
    return out


def _hash(rows: list) -> str:
    return hashlib.sha256(repr(sorted(repr(tuple(r)) for r in rows)).encode("utf-8")).hexdigest()[:16]
