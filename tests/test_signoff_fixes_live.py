"""The fix round of the sign-off workflow, live, on a small application of its own (every object named sf_..., created
here and dropped at the end; its PostgreSQL port in the database sqlverify_sfix). Skipped unless both servers are
named, as in tests/test_signoff_live.py: SQLVERIFY_TEST_ORA with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG
with SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases).

Checked: three runs on an unchanged target are the same and every object stays UNCHANGED (fingerprints included);
a second state of the target in which a function and a view differ with the same verdict but other values is
CHANGED, with the reason in the detail, and stops --exit-on-new (G1); floating values compared with Oracle's exact
numbers at the built-in tolerance are shown and counted (G2); the record holds the schemas read and the previous
report's path (G3); an evidence row lists only the columns that differ (G5)."""
from __future__ import annotations

import json
import os

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_sfix")
ORACLE = [
    "CREATE TABLE sf_items (id NUMBER(10) PRIMARY KEY, price NUMBER(12,2), note VARCHAR2(20))",
    "INSERT INTO sf_items VALUES (1, 10, 'a')",
    "INSERT INTO sf_items VALUES (2, 20, NULL)",
    "INSERT INTO sf_items VALUES (3, 30, 'c')",
    "CREATE VIEW sf_v_price AS SELECT id, price, note FROM sf_items",
    "CREATE VIEW sf_v_ratio AS SELECT id, price / 3 AS r FROM sf_items",
    "CREATE FUNCTION sf_f_val(p_n NUMBER) RETURN NUMBER IS BEGIN RETURN p_n * 10; END;",
]
# the first state of the port: row 2's price is wrong (its note is NULL on both sides), and p_n = 1 gives NULL
STATE_A = """
CREATE SCHEMA app;
CREATE TABLE app.sf_items (id numeric(10) PRIMARY KEY, price numeric(12,2), note varchar(20));
CREATE VIEW app.sf_v_price AS SELECT id, CASE WHEN id = 2 THEN price + 1 ELSE price END AS price, note
  FROM app.sf_items;
CREATE VIEW app.sf_v_ratio AS SELECT id, (price::float8 / 3) * (1 + 1e-12) AS r FROM app.sf_items;
CREATE FUNCTION app.sf_f_val(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_n = 1 THEN NULL ELSE p_n * 10 END $$;
"""
# the second state, after a "repair": the same verdicts, other values (row 3 now, and 0 where NULL was)
STATE_B = """
CREATE OR REPLACE VIEW app.sf_v_price AS SELECT id, CASE WHEN id = 3 THEN price + 1 ELSE price END AS price, note
  FROM app.sf_items;
CREATE OR REPLACE FUNCTION app.sf_f_val(p_n numeric) RETURNS numeric LANGUAGE sql AS
$$ SELECT CASE WHEN p_n = 1 THEN 0 ELSE p_n * 10 END $$;
"""
RULES = "[rules]\nsignificant_digits = 15\n"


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
    _oracle(["DROP VIEW sf_v_price", "DROP VIEW sf_v_ratio", "DROP FUNCTION sf_f_val", "DROP TABLE sf_items PURGE"],
            ignore=True)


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
    _pg(STATE_A, DATABASE)
    yield PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app"
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _drop_oracle()


def _run(tmp_path: os.PathLike, target: str, name: str, *extra: str) -> tuple[int, dict, str]:
    out = os.path.join(str(tmp_path), name)
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--only", "^sf_",
                     "--out", out] + list(extra))
    with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
        rep = json.load(f)
    with open(os.path.join(out, "report.md"), encoding="utf-8") as f:
        md = f.read()
    return code, rep, md


def _by(rep: dict) -> dict:
    return {o["name"]: o for o in rep["objects"]}


def test_same_verdict_changes_are_changed_and_repeat_runs_unchanged(target: str, tmp_path: os.PathLike) -> None:
    acc = os.path.join(str(tmp_path), "a.toml")
    with open(acc, "w", encoding="utf-8") as f:
        f.write(RULES)
    code, one, md = _run(tmp_path, target, "one", "--accept", acc)
    objs = _by(one)
    assert code == 1
    assert objs["sf_v_price"]["verdict"] == "DIFFERENT" and objs["sf_f_val"]["verdict"] == "DIFFERENT"
    assert objs["sf_v_price"]["fingerprint"]["items"] == 2 and objs["sf_f_val"]["fingerprint"]["items"] >= 1
    # G5: row 2's NOTE is NULL on both sides: the evidence row lists PRICE only
    assert [p["columns"] for p in objs["sf_v_price"]["evidence"]["pairs"]] == [["PRICE"]]
    # G2: an exact quotient against a float computed a little off: agreed only at the built-in tolerance
    ratio = objs["sf_v_ratio"]
    assert ratio["verdict_text"] == "SAME ON 3", (ratio["verdict_text"], ratio["reason"])
    assert ratio["float_tolerance"]["agreed_only_at_tolerance"] == 3
    assert ratio["float_tolerance"]["would_differ_at_significant_digits"] == 3
    assert one["signoff"]["objects_agreeing_only_at_float_tolerance"] == 1
    assert "the built-in tolerance governs" in md
    # G3: the schemas read and the previous report's path
    rec = one["signoff"]["record"]
    assert [x.lower() for x in rec["source"]["schemas"]] == ["app"] and rec["target"]["schemas"] == ["app"]
    # three runs on the unchanged target: the same, every object UNCHANGED
    prev = os.path.join(str(tmp_path), "one", "report.json")
    code, two, _ = _run(tmp_path, target, "two", "--accept", acc, "--previous", prev, "--exit-on-new")
    assert code == 0 and two["signoff"]["record"]["previous_report"]["path"] == prev
    prev2 = os.path.join(str(tmp_path), "two", "report.json")
    code, three, _ = _run(tmp_path, target, "three", "--accept", acc, "--previous", prev2, "--exit-on-new")
    assert code == 0
    for rep in (two, three):
        cats = {r["name"]: r["category"] for r in rep["since_last_run"]["objects"]}
        assert set(cats.values()) == {"UNCHANGED"}, cats
    for n in ("sf_v_price", "sf_f_val"):
        assert _by(one)[n]["fingerprint"] == _by(two)[n]["fingerprint"] == _by(three)[n]["fingerprint"]
    # the repair: the same verdicts, other values
    _pg(STATE_B, DATABASE)
    prev3 = os.path.join(str(tmp_path), "three", "report.json")
    code, four, md = _run(tmp_path, target, "four", "--accept", acc, "--previous", prev3, "--exit-on-new")
    rows = {r["name"]: r for r in four["since_last_run"]["objects"]}
    assert code == 1  # --exit-on-new counts CHANGED
    assert _by(four)["sf_v_price"]["verdict"] == "DIFFERENT" and _by(four)["sf_f_val"]["verdict"] == "DIFFERENT"
    assert rows["sf_v_price"]["category"] == "CHANGED" and rows["sf_f_val"]["category"] == "CHANGED"
    assert "other evidence: 2 rows on one side only that were not before; 2 rows on one side only before that are " \
           "not now" in rows["sf_v_price"]["detail"]
    assert "calls that differed before now differ otherwise" in rows["sf_f_val"]["detail"]
    assert rows["sf_v_ratio"]["category"] == "UNCHANGED"
    assert "other evidence" in md
