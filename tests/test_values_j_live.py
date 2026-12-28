"""Live, fifth round, Oracle against PostgreSQL. Skipped unless SQLVERIFY_TEST_ORA (a schema used for tests only: the
objects named JV_... are dropped and created in it) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with
SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases: the database sqlverify_values is dropped and created)
are set; both are removed at the end.

J1: a procedure that accepts a rate only strictly between 0 and 0.5 and stores BASE * rate; its port keeps the rate in
a numeric(5,2), so a rate of three decimals is rounded on the target only: a difference in effects. J2: a column
VARCHAR2(10 BYTE) against varchar(10), written by a procedure and by the statements of a trigger's table: six two-byte
characters fail on Oracle (ORA-12899) and are written on PostgreSQL. J3: a package whose procedure reads a variable
only its initialising procedure sets.

0.3.0: L2, a procedure that stores ten times a NUMBER parameter (JV_SET_AMT) and a function that doubles one
(JV_TWICE): 1E126 and 1E-131, beyond what Oracle's NUMBER holds, are not made (not_fit) on both call paths (a PL/SQL
block, SQL); the largest number NUMBER holds is passed, and times ten overflows in Oracle's SQL (ORA-01426), doubled in
PL/SQL it becomes an infinity, while PostgreSQL keeps the values: the flag differs_only_at_number_edges, the cause
oracle-number-range-edges, and the rule number_edges_set_aside in a second run. L3, a procedure that divides by its
parameter (JV_RATIO): a long decimal shows the digits of the division, the cause oracle-number-division-digits. L4, a
table with a key of two columns and an update trigger (JV_LINES): a key column shifted by one over two rows fails on
PostgreSQL only with a duplicate key, the cause pg-unique-key-checked-row-by-row."""
from __future__ import annotations

import json
import os

import pytest

from live_names import pg_database
from sqlverify import cli, functions
from sqlverify.endpoint import parse
from sqlverify.verdicts import DIFFERENT_EFFECTS, DIFFERS, ERROR1

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
DATABASE = pg_database("sqlverify_values")

ORA_DDL = [
    "CREATE TABLE JV_ACC (ID NUMBER(10) PRIMARY KEY, BASE NUMBER, AMOUNT NUMBER)",
    "INSERT INTO JV_ACC VALUES (1, 100, 0)",
    "CREATE TABLE JV_NOTES (ID NUMBER(10) PRIMARY KEY, NOTE VARCHAR2(10 BYTE))",
    "INSERT INTO JV_NOTES VALUES (1, 'n1')",
    "CREATE TABLE JV_LOG (ID NUMBER(10) PRIMARY KEY, NOTE VARCHAR2(10 BYTE))",
    "INSERT INTO JV_LOG VALUES (1, 'l1')",
    "CREATE TABLE JV_AUDIT (ID NUMBER(10), WHAT VARCHAR2(1))",
    """CREATE OR REPLACE TRIGGER JV_LOG_AI AFTER INSERT ON JV_LOG FOR EACH ROW
BEGIN
  INSERT INTO JV_AUDIT VALUES (:NEW.ID, 'i');
END;""",
    """CREATE OR REPLACE PROCEDURE JV_APPLY(P_ID NUMBER, P_RATE NUMBER) IS
BEGIN
  IF P_RATE <= 0 OR P_RATE >= 0.5 THEN RAISE_APPLICATION_ERROR(-20001, 'rate out of range'); END IF;
  UPDATE JV_ACC SET AMOUNT = BASE * P_RATE WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE PROCEDURE JV_NOTE(P_ID NUMBER, P_TEXT VARCHAR2) IS
BEGIN
  UPDATE JV_NOTES SET NOTE = P_TEXT WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE PACKAGE JV_INV AS
  g_rate NUMBER;
  PROCEDURE init;
  PROCEDURE bill(p_id NUMBER);
END;""",
    """CREATE OR REPLACE PACKAGE BODY JV_INV AS
  PROCEDURE init IS BEGIN g_rate := 0.1; END;
  PROCEDURE bill(p_id NUMBER) IS BEGIN UPDATE JV_ACC SET AMOUNT = BASE * g_rate WHERE ID = p_id; END;
END;""",
    "CREATE TABLE JV_AMT (ID NUMBER(10) PRIMARY KEY, V NUMBER)",
    "INSERT INTO JV_AMT VALUES (1, 5)",
    """CREATE OR REPLACE PROCEDURE JV_SET_AMT(P_ID NUMBER, P_V NUMBER) IS
BEGIN
  UPDATE JV_AMT SET V = P_V * 10 WHERE ID = P_ID;
END;""",
    """CREATE OR REPLACE FUNCTION JV_TWICE(P_V NUMBER) RETURN NUMBER IS
BEGIN
  RETURN P_V * 2;
END;""",
    "CREATE TABLE JV_NOTES200 (ID NUMBER(10) PRIMARY KEY, NOTE VARCHAR2(200 BYTE), AMOUNT NUMBER)",
    "INSERT INTO JV_NOTES200 VALUES (1, 'n1', 0)",
    """CREATE OR REPLACE PROCEDURE JV_NOTE200(P_ID NUMBER, P_TEXT VARCHAR2) IS
BEGIN
  IF P_TEXT = 'skip' THEN RETURN; END IF;
  UPDATE JV_NOTES200 SET NOTE = NVL(P_TEXT, '-'), AMOUNT = P_ID WHERE ID = 1;
END;""",
    "CREATE TABLE JV_ACC2 (ID NUMBER(10) PRIMARY KEY, BASE NUMBER, AMOUNT NUMBER)",
    "INSERT INTO JV_ACC2 VALUES (1, 100, 0)",
    """CREATE OR REPLACE PROCEDURE JV_RATIO(P_ID NUMBER, P_PCT NUMBER) IS
BEGIN
  UPDATE JV_ACC2 SET AMOUNT = BASE / P_PCT WHERE ID = P_ID;
END;""",
    "CREATE TABLE JV_LINES (ORD_ID NUMBER(10), LINE_NO NUMBER(5), QTY NUMBER(10), "
    "CONSTRAINT JV_LINES_PK PRIMARY KEY (ORD_ID, LINE_NO))",
    "INSERT INTO JV_LINES VALUES (7, 1, 10)",
    "INSERT INTO JV_LINES VALUES (7, 2, 20)",
    "INSERT INTO JV_LINES VALUES (7, 3, 30)",
    "INSERT INTO JV_LINES VALUES (8, 1, 40)",
    "CREATE TABLE JV_LINES_LOG (ORD_ID NUMBER(10), LINE_NO NUMBER(5), WHAT VARCHAR2(1))",
    """CREATE OR REPLACE TRIGGER JV_LINES_AU AFTER UPDATE ON JV_LINES FOR EACH ROW
BEGIN
  INSERT INTO JV_LINES_LOG VALUES (:NEW.ORD_ID, :NEW.LINE_NO, 'u');
END;""",
]
PG_DDL = """
CREATE SCHEMA app_jv;
CREATE SCHEMA jv_inv;
CREATE TABLE app_jv.jv_acc (id numeric(10) PRIMARY KEY, base numeric, amount numeric);
INSERT INTO app_jv.jv_acc VALUES (1, 100, 0);
CREATE TABLE app_jv.jv_notes (id numeric(10) PRIMARY KEY, note varchar(10));
INSERT INTO app_jv.jv_notes VALUES (1, 'n1');
CREATE TABLE app_jv.jv_log (id numeric(10) PRIMARY KEY, note varchar(10));
INSERT INTO app_jv.jv_log VALUES (1, 'l1');
CREATE TABLE app_jv.jv_audit (id numeric(10), what varchar(1));
CREATE FUNCTION app_jv.jv_log_ai_f() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_jv.jv_audit VALUES (NEW.id, 'i');
  RETURN NULL;
END $$;
CREATE TRIGGER jv_log_ai AFTER INSERT ON app_jv.jv_log FOR EACH ROW EXECUTE FUNCTION app_jv.jv_log_ai_f();
CREATE PROCEDURE app_jv.jv_apply(p_id numeric, p_rate numeric) LANGUAGE plpgsql AS $$
DECLARE l_rate numeric(5,2) := p_rate;
BEGIN
  IF p_rate <= 0 OR p_rate >= 0.5 THEN RAISE EXCEPTION 'rate out of range'; END IF;
  UPDATE app_jv.jv_acc SET amount = base * l_rate WHERE id = p_id;
END $$;
CREATE PROCEDURE app_jv.jv_note(p_id numeric, p_text varchar) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_jv.jv_notes SET note = p_text WHERE id = p_id;
END $$;
CREATE PROCEDURE jv_inv.init() LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('jv_inv.g_rate', '0.1', false);
END $$;
CREATE PROCEDURE jv_inv.bill(p_id numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_jv.jv_acc SET amount = base * current_setting('jv_inv.g_rate', true)::numeric WHERE id = p_id;
END $$;
CREATE TABLE app_jv.jv_amt (id numeric(10) PRIMARY KEY, v numeric);
INSERT INTO app_jv.jv_amt VALUES (1, 5);
CREATE PROCEDURE app_jv.jv_set_amt(p_id numeric, p_v numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_jv.jv_amt SET v = p_v * 10 WHERE id = p_id;
END $$;
CREATE FUNCTION app_jv.jv_twice(p_v numeric) RETURNS numeric LANGUAGE plpgsql AS $$
BEGIN
  RETURN p_v * 2;
END $$;
CREATE TABLE app_jv.jv_notes200 (id numeric(10) PRIMARY KEY, note varchar(200), amount numeric);
INSERT INTO app_jv.jv_notes200 VALUES (1, 'n1', 0);
CREATE PROCEDURE app_jv.jv_note200(p_id numeric, p_text varchar) LANGUAGE plpgsql AS $$
BEGIN
  IF p_text = 'skip' THEN RETURN; END IF;
  UPDATE app_jv.jv_notes200 SET note = COALESCE(NULLIF(p_text, ''), '-'), amount = p_id WHERE id = 1;
END $$;
CREATE TABLE app_jv.jv_acc2 (id numeric(10) PRIMARY KEY, base numeric, amount numeric);
INSERT INTO app_jv.jv_acc2 VALUES (1, 100, 0);
CREATE PROCEDURE app_jv.jv_ratio(p_id numeric, p_pct numeric) LANGUAGE plpgsql AS $$
BEGIN
  UPDATE app_jv.jv_acc2 SET amount = base / p_pct WHERE id = p_id;
END $$;
CREATE TABLE app_jv.jv_lines (ord_id numeric(10), line_no numeric(5), qty numeric(10),
  CONSTRAINT jv_lines_pk PRIMARY KEY (ord_id, line_no));
INSERT INTO app_jv.jv_lines VALUES (7, 1, 10), (7, 2, 20), (7, 3, 30), (8, 1, 40);
CREATE TABLE app_jv.jv_lines_log (ord_id numeric(10), line_no numeric(5), what varchar(1));
CREATE FUNCTION app_jv.jv_lines_au_f() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_jv.jv_lines_log VALUES (NEW.ord_id, NEW.line_no, 'u');
  RETURN NULL;
END $$;
CREATE TRIGGER jv_lines_au AFTER UPDATE ON app_jv.jv_lines FOR EACH ROW EXECUTE FUNCTION app_jv.jv_lines_au_f();
"""
ORA_DROP = ["DROP TABLE JV_LOG PURGE", "DROP TABLE JV_AUDIT PURGE", "DROP TABLE JV_ACC PURGE",
            "DROP TABLE JV_NOTES PURGE", "DROP PROCEDURE JV_APPLY", "DROP PROCEDURE JV_NOTE", "DROP PACKAGE JV_INV",
            "DROP TABLE JV_AMT PURGE", "DROP PROCEDURE JV_SET_AMT", "DROP FUNCTION JV_TWICE", "DROP TABLE JV_ACC2 PURGE", "DROP TABLE JV_NOTES200 PURGE", "DROP PROCEDURE JV_NOTE200",
            "DROP PROCEDURE JV_RATIO", "DROP TABLE JV_LINES PURGE", "DROP TABLE JV_LINES_LOG PURGE"]


def _ora():  # noqa: ANN202 (a python-oracledb connection)
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    return oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))


def _drop_oracle() -> None:
    import oracledb
    con = _ora()
    cur = con.cursor()
    for st in ORA_DROP:
        try:
            cur.execute(st)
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
def run(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, str]:
    _drop_oracle()
    con = _ora()
    cur = con.cursor()
    for st in ORA_DDL:
        cur.execute(st)
    con.commit()
    cur.execute("SELECT object_name FROM user_objects WHERE object_name LIKE 'JV\\_%' ESCAPE '\\' "
                "AND status <> 'VALID'")
    assert cur.fetchall() == []
    con.close()
    _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    _pg("CREATE DATABASE %s" % DATABASE)
    _pg(PG_DDL, DATABASE)
    estate = PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE + "?schema=app_jv"
    out = str(tmp_path_factory.mktemp("values"))
    mp = pytest.MonkeyPatch()
    mp.setenv("SQLVERIFY_SOURCE_PASSWORD", os.environ["SQLVERIFY_TEST_ORA_PASSWORD"])
    mp.setenv("SQLVERIFY_TARGET_PASSWORD", os.environ["SQLVERIFY_TEST_PG_PASSWORD"])
    try:
        cli.main(["--source-is-a-copy", "--target-is-a-copy",
                  "--source", ORA, "--target", estate, "--out", out, "--only", "^jv_", "--objects",
                  "functions,procedures,triggers", "--compare-effects", "--call-timeout", "10"])
        res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
        md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
        # L2: the same procedure again, with the rule that sets the calls at the edges of the number types aside
        acc = os.path.join(out, "rules.toml")
        with open(acc, "w", encoding="utf-8") as f:
            f.write("[rules]\nnumber_edges_set_aside = true\n")
        out2 = os.path.join(out, "rule")
        cli.main(["--source-is-a-copy", "--target-is-a-copy",
                  "--source", ORA, "--target", estate, "--out", out2, "--only", "^jv_set_amt$", "--objects",
                  "procedures", "--compare-effects", "--call-timeout", "10", "--accept", acc])
        res["rule_run"] = json.load(open(os.path.join(out2, "report.json"), encoding="utf-8"))
        res["rule_run_md"] = open(os.path.join(out2, "report.md"), encoding="utf-8").read()
    finally:
        mp.undo()
        _drop_oracle()
        _pg("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    return res, md


def _obj(res: dict, name: str) -> dict:
    by = {o["name"]: o for o in res["objects"]}
    assert name in by, (sorted(by), [(x["name"], x["reason"][:120]) for x in res["left_out"]])
    return by[name]


def test_j1_a_rate_inside_the_accepted_range_at_one_decimal_more(run: tuple[dict, str]) -> None:
    res, _ = run
    o = _obj(res, "jv_apply")
    assert o["verdict"] == DIFFERENT_EFFECTS, o["reason"]
    nums = [c for c in o["calls"] if c["values_from"] == functions.ORIGIN_NUMBER]
    differ = [c for c in nums if c["outcome"] == "differs"]
    assert differ, [(c["values"], c["outcome"]) for c in nums]
    assert {c["values"][1]["dec"] for c in differ} & {"0.186", "0.195", "0.18568"}


def test_j2_a_byte_sized_column_written_by_a_procedure_and_a_trigger_statement(run: tuple[dict, str]) -> None:
    res, md = run
    o = _obj(res, "jv_note")
    assert o["verdict"] in DIFFERS, o["reason"]
    c = [c for c in o["calls"] if c["values"][1] == "é" * 6][0]
    assert c["values_from"] == functions.ORIGIN_LENGTH and c["outcome"] == "error_source", c
    assert "ORA-12899" in c["source"]["error"]
    lens = [c for c in o["calls"] if c["values_from"] == functions.ORIGIN_LENGTH]
    assert len(lens) >= 3  # the column's 10, 11 and 6 two-byte characters at least, within the 40 calls
    t = _obj(res, "jv_log:insert")
    assert t["verdict"] in (ERROR1, DIFFERENT_EFFECTS), t["reason"]
    s = [c for c in t["calls"] if "6 two-byte characters" in c["values"][0]][0]
    assert s["outcome"] == "error_source" and "ORA-12899" in s["source"]["error"]
    # one character more than both columns hold fails on both sides (the target's literal is not cut by a cast)
    s11 = [c for c in t["calls"] if "11 one-byte characters" in c["values"][0]][0]
    assert s11["outcome"] == "error_both", s11
    print("length values of jv_note within its calls: %d of %d" % (len(lens), len(o["calls"])))


def test_j3_a_routine_that_reads_a_variable_only_the_init_routine_sets(run: tuple[dict, str]) -> None:
    res, md = run
    o = _obj(res, "jv_inv.bill")
    assert o["package_state_read"] == {"source": ["JV_INV.G_RATE"], "target": ["jv_inv.g_rate"]}
    assert "it reads package variables that another routine sets (source JV_INV.G_RATE; target jv_inv.g_rate): it " \
           "was called in a fresh session state, so its behaviour after a set-up call was not compared" in o["reason"]
    assert res["summary"]["reads_state_set_elsewhere"] >= 1
    assert "Routines that read package variables only another routine sets" in md
    assert "package_state_read" not in _obj(res, "jv_inv.init")


def test_named_causes_bytes_against_characters_and_a_scale_on_one_side(run: tuple[dict, str]) -> None:
    res, md = run

    def ids(o: dict) -> list[str]:
        return [c["id"] for c in o.get("causes", [])]
    # J2: the six two-byte characters refused by VARCHAR2(10 BYTE) on Oracle and taken by varchar(10)
    for name in ("jv_note", "jv_log:insert"):
        o = _obj(res, name)
        # 0.3.0: a numeric parameter (P_ID) also takes the numbers at the edges of the number types, whose overflow
        # on Oracle is named with its own cause
        assert ids(o)[0] == "oracle-byte-length-multibyte-text", (name, o.get("causes"), o["reason"])
        assert set(ids(o)) <= {"oracle-byte-length-multibyte-text", "oracle-number-range-edges"}, ids(o)
        assert "ORA-12899 at a size of 10 bytes" in o["causes"][0]["matched_because"]
    # J1: a rate of three decimals, rounded by the target's numeric(5,2) only
    a = _obj(res, "jv_apply")
    assert ids(a)[:1] == ["port-numeric-scale-rounds-one-side"], (a.get("causes"), a["reason"], [
        (c["tid"], c["values"], c["outcome"], c.get("note", "")[-60:]) for c in a["calls"]
        if c["values_from"] == functions.ORIGIN_NUMBER])
    assert set(ids(a)) <= {"port-numeric-scale-rounds-one-side", "oracle-number-range-edges"}, ids(a)
    assert "(source none, target (5,2)" in a["causes"][0]["matched_because"]
    assert "Cause (from the cause table, `oracle-byte-length-multibyte-text`)" in md
    assert "Cause (from the cause table, `port-numeric-scale-rounds-one-side`)" in md
    assert res["summary"]["differ_with_cause"] >= 3
    # no cause where the evidence does not show one
    # (0.3.0: its numeric parameter takes the numbers at the edges, whose overflow on Oracle has its own cause)
    assert ids(_obj(res, "jv_inv.bill")) in ([], ["oracle-number-range-edges"])
    for name in ("jv_note", "jv_log:insert", "jv_apply"):
        print(name, _obj(res, name)["verdict_text"], "|", _obj(res, name)["causes"][0]["matched_because"])


# ---------------------------------------------------------------- 0.3.0

def test_l2_a_procedure_storing_a_number_at_the_edges_flag_cause_and_rule(run: tuple[dict, str]) -> None:
    res, md = run
    big_v, tiny_v = {"dec": "1" + "0" * 126}, {"dec": "0." + "0" * 130 + "1"}
    mx = functions.dec(functions.NUMBER_MAX)
    # M1: beyond what Oracle's NUMBER holds, not made on either call path (a PL/SQL block; SQL), with the reason
    for name, i in (("jv_set_amt", 1), ("jv_twice", 0)):
        o = _obj(res, name)
        for v, word in ((big_v, "more"), (tiny_v, "less")):
            cs = [c for c in o["calls"] if c["values"][i] == v]
            assert cs and all(c["outcome"] == "not_fit" for c in cs), (name, cs)
            assert cs[0]["not_fit"][0]["side"] == "source" and cs[0]["not_fit"][0]["why"].startswith(
                "%s than the source's number type holds" % word), cs[0]["not_fit"]
    # the largest number NUMBER holds is passed and compared: doubled in PL/SQL it is an infinity on Oracle
    tw = _obj(res, "jv_twice")
    c = [c for c in tw["calls"] if c["values"] == [mx]][0]
    assert c["outcome"] == "differs" and c["source"] == {"dec": "1" + "0" * 126}, c
    assert tw.get("differs_only_at_number_edges") is True and "oracle-number-range-edges" in [
        x["id"] for x in tw.get("causes", [])], (tw["reason"], tw.get("causes"))
    print("jv_twice", tw["verdict_text"], "|", tw["causes"][0]["matched_because"], "|", c["target"])
    o = _obj(res, "jv_set_amt")
    assert o["verdict"] in DIFFERS, o["reason"]
    edges = [c for c in o["calls"] if c["values_from"] == functions.ORIGIN_EDGE]
    m = [c for c in edges if c["values"][1] == mx][0]
    assert m["outcome"] == "error_source" and "ORA-01426" in m["source"]["error"], m
    assert "9." + "9" * 37 + "E125" in m["source_sql"]
    # every call not in agreement passes such a number: flagged, counted, shown
    assert o.get("differs_only_at_number_edges") is True, [(c["values"], c["outcome"]) for c in o["calls"]
                                                           if c["outcome"] not in ("same", "error_both")]
    assert functions.EDGES_ONLY in o["reason"]
    assert res["summary"]["differ_only_at_number_edges"] >= 2
    assert "`differs_only_at_number_edges`" in md
    assert [c["id"] for c in o.get("causes", [])] == ["oracle-number-range-edges"], o.get("causes")
    print("jv_set_amt", o["verdict_text"], "|", o["causes"][0]["matched_because"], "|", o["reason"][:300])
    print("jv_set_amt max:", m["source"]["error"][:160].replace("\n", " "), "| target:", m["target"])
    # the rule: the calls at the edges set aside, the verdict rests on the others
    r = res["rule_run"]
    o2 = [x for x in r["objects"] if x["name"] == "jv_set_amt"][0]
    assert o2["verdict"] == "NO DIFFERENCE IN n CALLS" and o2["strict"]["verdict"] == o["verdict"], o2["reason"]
    assert "set aside under the rule number_edges_set_aside" in o2["reason"]
    assert o2["agree_only_under"]["number_edges_set_aside"] == sum(
        c["outcome"] not in ("same", "error_both") for c in o["calls"] if c["values_from"] == functions.ORIGIN_EDGE
        and c["outcome"] not in ("not_fit", "not_made_time_limit"))
    assert r["exit_code"] == 0 and "number_edges_set_aside" in res["rule_run_md"]
    print("jv_set_amt under the rule:", o2["verdict_text"], "|", o2["reason"][:300])


def test_l3_a_division_by_a_long_decimal_names_the_digits_of_the_division(run: tuple[dict, str]) -> None:
    res, _ = run
    o = _obj(res, "jv_ratio")
    assert o["verdict"] in DIFFERS, o["reason"]
    longs = [c for c in o["calls"] if c["values_from"] == functions.ORIGIN_NUMBER and
             ("(20 decimals" in c.get("note", "") or "(30 decimals" in c.get("note", ""))]
    assert longs and any(c["outcome"] == "differs" for c in longs), [(c["values"], c["outcome"]) for c in longs]
    ids = [c["id"] for c in o.get("causes", [])]
    assert "oracle-number-division-digits" in ids, (o.get("causes"), o["reason"])
    why = [c for c in o["causes"] if c["id"] == "oracle-number-division-digits"][0]["matched_because"]
    assert "decimals gives a number that agrees to 12 significant digits" in why and "target keeping fewer" in why
    print("jv_ratio", o["verdict_text"], "|", why)


def test_l4_a_key_shifted_over_two_rows_fails_on_postgresql_only(run: tuple[dict, str]) -> None:
    res, md = run
    t = _obj(res, "jv_lines:update")
    assert t["verdict"] in DIFFERS, (t["reason"], [(c["values"], c["outcome"], c["source"], c["target"],
                                                    c["source_sql"]) for c in t["calls"] if c["outcome"] != "same"])
    k = [c for c in t["calls"] if c["values_from"] == "update a key column over several rows"]
    assert len(k) == 1, [c["values_from"] for c in t["calls"]]
    k = k[0]
    assert k["values"][0] == "UPDATE: line_no + 1 over the two rows 2 and 3 with ord_id = 7 (key ord_id, line_no)"
    assert k["outcome"] == "error_target" and "duplicate key value" in k["target"]["error"], k
    m = [c for c in t["calls"] if c["values_from"] == "update several rows at once"]
    assert len(m) == 1 and m[0]["outcome"] == "same", m
    assert "pg-unique-key-checked-row-by-row" in [c["id"] for c in t.get("causes", [])], t.get("causes")
    assert "Cause (from the cause table, `pg-unique-key-checked-row-by-row`)" in md
    print("jv_lines:update", t["verdict_text"], "|", [c["matched_because"] for c in t["causes"]])
    print("jv_lines k1:", k["source_sql"], "|", k["target"]["error"][:200].replace("\n", " "), "| source:",
          json.dumps(k["source"])[:200])


def test_n2_the_multibyte_value_at_a_column_size_is_made_with_every_derived_source_active(run: tuple[dict, str]) -> None:
    """0.3.0, N1/N2: a procedure with a number and a text parameter that writes a VARCHAR2(200 BYTE) column; with the
    literals, the lengths, the numbers at a scale and long decimals, and the numbers at the edges all active, the
    two-byte text of 101 characters (202 bytes) at that column's size is still made: it fails on Oracle only."""
    res, _ = run
    o = _obj(res, "jv_note200")
    by = o["calls_by_origin"]
    for origin in (functions.ORIGIN_LITERAL, functions.ORIGIN_LENGTH, functions.ORIGIN_NUMBER, functions.ORIGIN_EDGE):
        assert by.get(origin), (origin, by)
    c = [c for c in o["calls"] if c["values"][1] == "'é' x 101"]
    assert c and c[0]["outcome"] == "error_source" and "ORA-12899" in c[0]["source"]["error"], c
    assert o["verdict"] == ERROR1, (o["verdict"], o["reason"])
    made = [c for c in o["calls"] if c["outcome"] not in ("not_fit", "not_made_time_limit")]
    assert len(made) <= 100  # effects.MAX_ROUTINE_CALLS
    print("jv_note200", o["verdict_text"], by, "|", o["reason"][:200])
