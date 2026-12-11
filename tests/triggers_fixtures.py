"""Loading the trigger fixtures of phase 3 (tests/fixtures/oracle_triggers.sql and postgres_triggers.sql) for the live
tests, and hashes of every table's rows and the sequences' states (to show that a run left the copy as it was)."""
from __future__ import annotations

import os
import re

from effects_fixtures import _hash, oracle_connect
from sqlverify.endpoint import parse
from live_names import pg_database

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
PG_DATABASE = pg_database("sqlverify_triggers")
PG_SCHEMA = "app4"


def _ora_names() -> dict:
    """The fixture's objects by type, read from its text (every CREATE of a TG_... object)."""
    text = open(os.path.join(FIX, "oracle_triggers.sql"), encoding="utf-8").read()
    out: dict = {}
    for typ, name in re.findall(r"(?im)^CREATE\s+(TABLE|SEQUENCE|TRIGGER|VIEW|PROCEDURE|PACKAGE)\s+(tg_\w+)", text):
        out.setdefault(typ.upper(), []).append(name.upper())
    return out


def tables() -> list[str]:
    return _ora_names().get("TABLE", [])


def drop_oracle(url: str, password_env: str) -> None:
    """Drop the fixture's objects (all named TG_...); the schema trigger first, which fires on every DDL."""
    import oracledb
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    names = _ora_names()
    drops = ["DROP TRIGGER %s" % n for n in names.get("TRIGGER", []) if n == "TG_SCHEMA_DDL"] + \
        ["DROP VIEW %s" % n for n in names.get("VIEW", [])] + \
        ["DROP TABLE %s CASCADE CONSTRAINTS PURGE" % n for n in names.get("TABLE", [])] + \
        ["DROP SEQUENCE %s" % n for n in names.get("SEQUENCE", [])] + \
        ["DROP PROCEDURE %s" % n for n in names.get("PROCEDURE", [])] + \
        ["DROP PACKAGE %s" % n for n in names.get("PACKAGE", [])]
    for st in drops:
        try:
            cur.execute(st)
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


def load_oracle(url: str, password_env: str) -> None:
    drop_oracle(url, password_env)
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    text = open(os.path.join(FIX, "oracle_triggers.sql"), encoding="utf-8").read()
    for st in re.split(r"(?m)^/\s*$", text):
        st = "\n".join(line for line in st.splitlines() if not line.startswith("-- ")).strip()
        if st:
            cur.execute(st)
    con.commit()
    cur.execute("SELECT object_name, object_type FROM user_objects WHERE status <> 'VALID' AND object_name LIKE 'TG\\_%' "
                "ESCAPE '\\'")
    bad = cur.fetchall()
    con.close()
    assert not bad, bad


def drop_postgres(url: str, password_env: str) -> None:
    import psycopg
    ep = parse(url, password_env)
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=ep.database or "postgres", autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS %s WITH (FORCE)" % PG_DATABASE)


def load_postgres(url: str, password_env: str) -> str:
    """A new database holding the port; returns its URL with the schema app4."""
    import psycopg
    ep = parse(url, password_env)
    drop_postgres(url, password_env)
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password,
                         dbname=ep.database or "postgres", autocommit=True) as c:
        c.execute("CREATE DATABASE %s" % PG_DATABASE)
    text = open(os.path.join(FIX, "postgres_triggers.sql"), encoding="utf-8").read()
    with psycopg.connect(host=ep.host, port=ep.port, user=ep.user, password=ep.password, dbname=PG_DATABASE,
                         autocommit=True) as c:
        c.execute(text)
    return "postgresql://%s@%s:%d/%s?schema=%s" % (ep.user, ep.host, ep.port, PG_DATABASE, PG_SCHEMA)


def oracle_state(url: str, password_env: str) -> dict:
    """Per table, a hash of its rows; per sequence, LAST_NUMBER."""
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    out = {}
    for t in tables():
        cur.execute("SELECT * FROM %s" % t)
        out[t.lower()] = _hash(cur.fetchall())
    cur.execute("SELECT sequence_name, last_number FROM user_sequences WHERE sequence_name LIKE 'TG\\_%' ESCAPE '\\'")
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
        for t in [x.lower() for x in tables()]:
            out[t] = _hash(c.execute("SELECT * FROM %s.%s" % (PG_SCHEMA, t)).fetchall())
        for n, v in c.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = %s",
                              (PG_SCHEMA,)):
            out["seq " + n] = v
    return out


def oracle_count(url: str, password_env: str, table: str) -> int:
    con = oracle_connect(url, password_env)
    cur = con.cursor()
    cur.execute("SELECT COUNT(*) FROM %s" % table)
    n = int(cur.fetchone()[0])
    con.close()
    return n
