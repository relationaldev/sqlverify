"""Objects variable by nature, live, on a small application of its own (every object named sg_..., created here and
dropped at the end; its PostgreSQL port in the database sqlverify_sclock). Skipped unless both servers are named, as
in tests/test_signoff_live.py: SQLVERIFY_TEST_ORA with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with
SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases).

A function and a view return a code of the current 30-second window (as a one-time password does); the port adds 1,
so both differ on every run. Each run starts at the beginning of a window, so the two reads of one run fall in the
same window and agree (the run reports DIFFERENT, not UNDEFINED), and each run is in another window, so the values
move between runs. Three runs on the unchanged databases: every object stays UNCHANGED, the fingerprints are the
same, and --exit-on-new exits 0 (before, both were CHANGED on every run). A third object returns NULL on the target
every time: its stable difference is kept in its fingerprint, the same on every run."""
from __future__ import annotations

import json
import os
import time

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_sclock")
WINDOW = 30  # seconds of one code
ORA_CODE = "MOD(FLOOR(ROUND((CAST(SYS_EXTRACT_UTC(SYSTIMESTAMP) AS DATE) - DATE '1970-01-01') * 86400) / 30) * 7919, " \
           "1000000)"
PG_CODE = "mod(floor(extract(epoch from now()) / 30)::bigint * 7919, 1000000)"
ORACLE = [
    "CREATE TABLE sg_items (id NUMBER(10) PRIMARY KEY, price NUMBER(12,2))",
    "INSERT INTO sg_items VALUES (1, 10)",
    "INSERT INTO sg_items VALUES (2, 20)",
    "CREATE VIEW sg_v_code AS SELECT id, %s AS code FROM sg_items" % ORA_CODE,
    "CREATE VIEW sg_v_price AS SELECT id, price FROM sg_items",
    "CREATE FUNCTION sg_f_code RETURN NUMBER IS BEGIN RETURN %s; END;" % ORA_CODE,
    "CREATE FUNCTION sg_f_null RETURN NUMBER IS BEGIN RETURN %s; END;" % ORA_CODE,
]
PORT = """
CREATE SCHEMA app;
CREATE TABLE app.sg_items (id numeric(10) PRIMARY KEY, price numeric(12,2));
CREATE VIEW app.sg_v_code AS SELECT id, (%(c)s + 1)::numeric AS code FROM app.sg_items;
CREATE VIEW app.sg_v_price AS SELECT id, price FROM app.sg_items;
CREATE FUNCTION app.sg_f_code() RETURNS numeric LANGUAGE sql AS $$ SELECT (%(c)s + 1)::numeric $$;
CREATE FUNCTION app.sg_f_null() RETURNS numeric LANGUAGE sql AS $$ SELECT NULL::numeric WHERE %(c)s >= 0 $$;
""" % {"c": PG_CODE}


def _oracle(statements: list[str], ignore: bool = False) -> None:
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    for st in statements:
        try:
            cur.execute(st)
        except oracledb.DatabaseError:
            if not ignore:
                raise
    con.commit()
    con.close()


def _drop_oracle() -> None:
    _oracle(["DROP VIEW sg_v_code", "DROP VIEW sg_v_price", "DROP FUNCTION sg_f_code", "DROP FUNCTION sg_f_null",
             "DROP TABLE sg_items PURGE"], ignore=True)


def _pg(sql: str, database: str | None = None) -> None:
    from sqlverify.engines import connect
    url = PG if database is None else PG.split("?")[0].rsplit("/", 1)[0] + "/" + database
    eng = connect(parse(url, "SQLVERIFY_TEST_PG_PASSWORD"))
    r = eng.run(sql)
    eng.close()
    assert r.ok, r.error


@pytest.fixture(scope="module")
def target() -> str:
    _drop_oracle()
    _oracle(ORACLE)
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PORT, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app"
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _drop_oracle()


def _at_a_window_start(after: float = 0.0) -> float:
    """Wait for the start of the next 30-second window that begins after `after` (epoch seconds); its start."""
    now = time.time()
    start = (int(max(now, after) // WINDOW) + 1) * WINDOW
    time.sleep(max(0.0, start - now) + 0.2)
    return start


def _run(tmp_path: os.PathLike, target: str, name: str, *extra: str) -> tuple[int, dict, str, float]:
    start = _at_a_window_start()
    out = os.path.join(str(tmp_path), name)
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--only", "^sg_",
                     "--out", out] + list(extra))
    assert time.time() < start + WINDOW, "the run took longer than one window: its reads may span two codes"
    with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
        rep = json.load(f)
    with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
        md = f.read()
    return code, rep, md, start


def _by(rep: dict) -> dict:
    return {o["name"]: o for o in rep["objects"]}


def _codes(rep: dict) -> tuple:
    """The values the source returned in one run: the function's call and the view's rows on the source only."""
    o = _by(rep)
    return o["sg_f_code"]["calls"][0]["source"], json.dumps(o["sg_v_code"]["evidence"]["only_source"])


def test_values_that_move_between_runs_are_not_changes(target: str, tmp_path: os.PathLike) -> None:
    code, one, md, _ = _run(tmp_path, target, "one")
    objs = _by(one)
    assert code == 1
    # the two reads of the run agree (one window): the verdicts are what the calls show, with the note
    for n in ("sg_f_code", "sg_v_code", "sg_f_null"):
        assert objs[n]["verdict"] == "DIFFERENT", (n, objs[n]["verdict_text"], objs[n]["reason"])
        assert objs[n]["variable_by_nature"] and "depend on the clock or on chance" in objs[n]["reason"]
    assert not objs["sg_f_code"].get("unstable_calls")
    assert objs["sg_v_price"]["verdict_text"] == "SAME ON 2" and "variable_by_nature" not in objs["sg_v_price"]
    # the fingerprints keep no value; the stable NULL on the target is kept
    assert objs["sg_f_code"]["fingerprint"]["items"] == 0 and objs["sg_v_code"]["fingerprint"]["items"] == 0
    assert "rows" not in objs["sg_v_code"]["fingerprint"]
    assert objs["sg_f_null"]["fingerprint"]["items"] == 1
    assert objs["sg_f_null"]["calls"][0]["stable_difference"] == "NULL on the target"
    assert "depend on the clock or on chance" in md
    reports, prev = [one], os.path.join(str(tmp_path), "one", "report.json")
    for name in ("two", "three"):
        code, rep, md, _ = _run(tmp_path, target, name, "--previous", prev, "--exit-on-new")
        assert code == 0, rep["exit_code_meaning"]
        cats = {r["name"]: r["category"] for r in rep["since_last_run"]["objects"]}
        assert set(cats.values()) == {"UNCHANGED"}, cats
        assert all(_by(rep)[n]["verdict"] == "DIFFERENT" for n in ("sg_f_code", "sg_v_code", "sg_f_null"))
        # F2: the sentence of the exit code says what --exit-on-new counted, and what remains
        assert rep["exit_code_meaning"].startswith("nothing new or changed since the previous report differs")
        assert "3 differences not accepted remain, none new or changed (UNCHANGED 3)" in rep["exit_code_meaning"]
        assert "Exit code **0**: nothing new or changed" in md
        reports.append(rep)
        prev = os.path.join(str(tmp_path), name, "report.json")
    # the values moved between every two runs, and the fingerprints did not
    codes = [_codes(r) for r in reports]
    assert codes[0] != codes[1] and codes[1] != codes[2], codes
    for n in ("sg_f_code", "sg_v_code", "sg_f_null"):
        assert len({json.dumps(_by(r)[n]["fingerprint"], sort_keys=True) for r in reports}) == 1, n
