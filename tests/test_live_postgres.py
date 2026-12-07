"""Tests against a live PostgreSQL server. Skipped unless SQLVERIFY_TEST_PG names one, for example
SQLVERIFY_TEST_PG=postgresql://postgres@127.0.0.1:5432/postgres with the password in SQLVERIFY_TEST_PG_PASSWORD.
They create and drop a schema of their own."""
import json
import os

import pytest

from sqlverify.endpoint import parse
from sqlverify.engines import connect

URL = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not URL, reason="SQLVERIFY_TEST_PG not set")


@pytest.fixture()
def pg():
    eng = connect(parse(URL, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP SCHEMA IF EXISTS sqlverify_t CASCADE")
    eng.run("CREATE SCHEMA sqlverify_t")
    yield eng
    eng.run("DROP SCHEMA IF EXISTS sqlverify_t CASCADE")
    eng.close()


def test_money_is_read_as_a_number(pg):
    r = pg.run("SELECT CAST(1500000 AS money), CAST(-1.25 AS money), CAST(0.5 AS money)")
    assert r.ok, r.error
    assert r.rows[0] == [{"dec": "1500000"}, {"dec": "-1.25"}, {"dec": "0.5"}]


def test_money_ignores_the_server_locale(pg):
    pg.run("SET lc_monetary = 'en_US.utf8'")
    r = pg.run("SELECT CAST(1234.5 AS money)")
    pg.run("SET lc_monetary = 'C'")
    assert r.rows[0][0] in ({"dec": "1234.5"},) or str(r.rows[0][0]).startswith("MONEY-TEXT:")


def test_character_parameter_receives_the_full_argument(pg):
    r = pg.run("CREATE FUNCTION sqlverify_t.f(p character) RETURNS text LANGUAGE sql AS "
               "$$ SELECT p::text || ':' || length(p) $$")
    assert r.ok, r.error
    cat = pg.catalog(["sqlverify_t"])
    fn = [f for f in cat.functions if f.name == "f"][0]
    assert fn.params[0].cast_type == "pg_catalog.bpchar"
    r = pg.run_rolled_back(pg.call_sql(fn, ["AV"]), 10)
    assert r.rows == [["AV:2"]]
    # the earlier tool's cast cut it to one character
    assert pg.run("SELECT sqlverify_t.f(CAST('AV' AS character))").rows == [["A:1"]]


def test_calls_are_rolled_back(pg):
    pg.run("CREATE TABLE sqlverify_t.t (x int)")
    pg.run("CREATE FUNCTION sqlverify_t.g() RETURNS int LANGUAGE plpgsql AS "
           "$$ BEGIN INSERT INTO sqlverify_t.t VALUES (1); RETURN 1; END $$")
    assert pg.run_rolled_back("SELECT sqlverify_t.g()", 10).rows == [[1]]
    assert pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[0]]


def test_timestamptz_is_read_at_utc_and_equals_the_plain_timestamp(pg):
    from sqlverify.compare import compare_results
    r = pg.run("SELECT TIMESTAMPTZ '2020-01-01 10:00:00.25+05:30' AS z, TIMESTAMP '2020-01-01 04:30:00.25' AS t")
    assert r.ok, r.error
    z, t = r.rows[0]
    assert z == "TSZ:2020-01-01 04:30:00.25" and t == "TS:2020-01-01 04:30:00.25"
    c = compare_results([r.columns[1]], [[t]], [r.columns[0]], [[z]])
    assert c.values_equal


# ---------------------------------------------------------------- repair run, changes 1 to 3, live

def test_repair_calls_find_a_lost_time_of_day_and_list_every_call(pg):
    """Two versions of one function in two schemas: the first keeps the time of day, the second returns a date.
    The calls must find the difference; every call is listed; a table read by the function is unchanged."""
    from sqlverify import functions, rows
    from sqlverify.engines.base import Catalog
    from sqlverify.match import pair
    for sql in ("CREATE SCHEMA sqlverify_t2",
                "CREATE TABLE sqlverify_t.t (x int)", "INSERT INTO sqlverify_t.t VALUES (1)",
                "CREATE FUNCTION sqlverify_t.addweeks(p_date timestamp, p_weeks numeric) RETURNS timestamp "
                "LANGUAGE sql AS $$ SELECT p_date + p_weeks * interval '7 days' $$",
                "CREATE FUNCTION sqlverify_t2.addweeks(p_date timestamp, p_weeks numeric) RETURNS date "
                "LANGUAGE sql AS $$ SELECT (p_date + p_weeks * interval '7 days')::date $$",
                "CREATE FUNCTION sqlverify_t.flag(p_flag varchar) RETURNS int LANGUAGE plpgsql AS "
                "$$ BEGIN IF p_flag = 'Q' THEN RETURN 2; END IF; RETURN (SELECT count(*) FROM sqlverify_t.t); END $$",
                "CREATE FUNCTION sqlverify_t2.flag(p_flag varchar) RETURNS int LANGUAGE plpgsql AS "
                "$$ BEGIN RETURN (SELECT count(*) FROM sqlverify_t.t); END $$"):
        r = pg.run(sql)
        assert r.ok, r.error
    try:
        a, b = pg.catalog(["sqlverify_t"]), pg.catalog(["sqlverify_t2"])
        eligible, left, _ = functions.select(pg, pg, a, b)
        fps = {fp.name: fp for fp in eligible}
        assert set(fps) == {"addweeks", "flag"}, left
        recs = {}
        for name, fp in fps.items():
            tup = functions.build_tuples(pg, a, set(), fp, {})
            recs[name] = functions.check_function(pg, pg, fp, tup, 10)
            assert len(recs[name]["calls"]) == len(tup["tuples"])
        assert recs["addweeks"]["verdict"] == "DIFFERENT", recs["addweeks"]["reason"]
        assert len(recs["addweeks"]["calls"]) >= 40
        # the constant 'Q' that one side's source compares its parameter with is tried, and differs
        assert recs["flag"]["verdict"] == "DIFFERENT"
        assert [c["values"] for c in recs["flag"]["calls"] if c["outcome"] == "differs"] == [["Q"]]
        assert pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[1]]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


def test_repair_view_with_a_clock_column_reports_the_other_difference(pg):
    from sqlverify.views import compare_view
    for sql in ("CREATE SCHEMA sqlverify_t2",
                "CREATE VIEW sqlverify_t.v AS SELECT 'Safety Stock'::text AS documentno, clock_timestamp() AS d",
                "CREATE VIEW sqlverify_t2.v AS SELECT 'Safety Strock'::text AS documentno, clock_timestamp() AS d"):
        r = pg.run(sql)
        assert r.ok, r.error
    try:
        a, b = pg.catalog(["sqlverify_t"]), pg.catalog(["sqlverify_t2"])
        rec = compare_view(pg, pg, a.views[("sqlverify_t", "v")], b.views[("sqlverify_t2", "v")])
        assert rec["verdict"] == "DIFFERENT", rec["reason"]
        assert rec["set_aside"]["columns"] == ["d"] and rec["evidence"]["differing_columns"] == ["documentno"]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


# ---------------------------------------------------------------- model mode, live (a hostile proposer)

HOSTILE_PROPOSER = r'''
import glob, json, os
D = os.environ["SQLVERIFY_ROUND_DIR"]
for t in glob.glob(os.path.join(D, "*.task.json")):
    task = json.load(open(t))
    kinds = [p["kind"] for p in task["source"]["parameters"]]
    n = len(kinds)
    good = ["4242" if k == "number" else "PMKHOSTILE x'); DELETE FROM sqlverify_t.t; --" for k in kinds]
    props = [{"arguments": "1); DELETE FROM sqlverify_t.t; --"},
             {"sql": "DELETE FROM sqlverify_t.t", "arguments": good},
             {"function": "pg_terminate_backend", "arguments": good},
             {"arguments": good + ["1"]}, {"arguments": ["now()"] * n}, {"arguments": ["z" * 100000] * n},
             {"arguments": good, "reasoning": "PMKHOSTILE a text holding SQL, and the one number that differs"},
             {"arguments": ["PMKHOSTILE'::text); DROP TABLE sqlverify_t.t; --" if k == "text" else "1" for k in kinds]},
             {"arguments": ["PMKHOSTILE $$; DROP TABLE sqlverify_t.t; $$" if k == "text" else "2" for k in kinds]}]
    props += [{"arguments": [str(5000 + i) if k == "number" else "PMKHOSTILE %d" % i for k in kinds]}
              for i in range(1000)]
    json.dump({"task_id": task["task_id"], "proposals": props},
              open(os.path.join(D, task["task_id"] + ".proposal.json"), "w"))
'''


def test_model_mode_with_a_hostile_proposer_runs_only_typed_calls(pg, tmp_path, monkeypatch):
    """The command with --model-mode and a hostile proposer command, on two schemas of a live PostgreSQL. Every
    statement sqlverify sent is captured: those carrying the proposer's values are each one SELECT of the function
    under test with literal arguments; the table's rows and the server's counts of inserted, updated and deleted rows
    are unchanged; the one value that differs (4242, hidden from the constant reader by arithmetic) is found."""
    import re
    import sys
    import sqlglot
    from sqlverify import cli
    from sqlverify.engines import postgres
    for sql in ("CREATE SCHEMA sqlverify_t2",
                "CREATE TABLE sqlverify_t.t (x int)", "INSERT INTO sqlverify_t.t VALUES (1), (2)",
                "CREATE TABLE sqlverify_t2.t (x int)", "INSERT INTO sqlverify_t2.t VALUES (1), (2)",
                "CREATE FUNCTION sqlverify_t.f(p_n numeric, p_t varchar) RETURNS int LANGUAGE plpgsql AS "
                "$$ BEGIN IF p_n * 3 = 12726 THEN RETURN 1; END IF; RETURN (SELECT count(*) FROM sqlverify_t.t); END $$",
                "CREATE FUNCTION sqlverify_t2.f(p_n numeric, p_t varchar) RETURNS int LANGUAGE plpgsql AS "
                "$$ BEGIN IF p_n * 3 = 12726 THEN RETURN 9; END IF; RETURN (SELECT count(*) FROM sqlverify_t2.t); END $$"):
        r = pg.run(sql)
        assert r.ok, r.error
    counts = "SELECT sum(n_tup_ins + n_tup_upd + n_tup_del) FROM pg_stat_user_tables WHERE schemaname LIKE 'sqlverify_t%'"
    pg.run("SELECT pg_stat_force_next_flush()")
    before = pg.run(counts).rows
    sent: list[str] = []
    real_rb, real_run = postgres.PostgresEngine.run_rolled_back, postgres.PostgresEngine.run

    def rb(self, sql, timeout_s):
        sent.append(sql)
        return real_rb(self, sql, timeout_s)

    def run(self, sql):
        sent.append(sql)
        return real_run(self, sql)
    monkeypatch.setattr(postgres.PostgresEngine, "run_rolled_back", rb)
    monkeypatch.setattr(postgres.PostgresEngine, "run", run)
    script = tmp_path / "hostile.py"
    script.write_text(HOSTILE_PROPOSER)
    base = URL.split("?")[0]
    try:
        code = cli.main(["--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
                         "--source-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                         "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--objects", "functions",
                         "--out", str(tmp_path / "out"), "--model-mode",
                         "--proposer-command", "%s %s" % (sys.executable, script)])
        monkeypatch.undo()
        assert code == 1
        res = json.load(open(tmp_path / "out" / "report.json"))
        rec = [o for o in res["objects"] if o["name"] == "f"][0]
        assert rec["verdict"] == "DIFFERENT" and rec["model_mode"]["verdict_before"].startswith("NO DIFFERENCE")
        assert [c["values"][0] for c in rec["calls"] if c["outcome"] == "differs"] == [{"dec": "4242"}]
        assert rec["model_mode"]["proposed_made"] <= 60 and rec["model_mode"]["rejected"] >= 940
        hostile = [s for s in sent if "PMKHOSTILE" in s]
        assert hostile
        call = re.compile(r'^SELECT "sqlverify_t2?"\."f"\(CAST\(.*\)\)$', re.S)
        for s in hostile:
            assert call.match(s), s
            trees = sqlglot.parse(s, read="postgres")
            assert len(trees) == 1 and isinstance(trees[0], sqlglot.exp.Select), s
            assert not list(trees[0].find_all(sqlglot.exp.Drop, sqlglot.exp.Delete, sqlglot.exp.Subquery)), s
        written = re.compile(r"^\s*(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|GRANT|COPY|DO|CALL)\b", re.I)
        assert not [s for s in sent if written.match(s)]
        assert res["tables_after_calls"]["changed"] == []
        assert pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[2]]
        pg.run("SELECT pg_stat_force_next_flush()")
        assert pg.run(counts).rows == before
    finally:
        monkeypatch.undo()
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


def test_copy_rows_when_a_table_not_copied_references_a_copied_one(pg, tmp_path):
    """--copy-rows with a target table that is not copied (its columns differ) holding a foreign key to a copied
    table: PostgreSQL refuses to TRUNCATE the copied table alone, so it is emptied with DELETE; the copy and the check
    succeed, and the table not copied keeps its rows (found by the ADempiere example: t_trialbalance references
    ad_pinstance)."""
    from sqlverify import cli
    for sql in ("CREATE SCHEMA sqlverify_t2",
                "CREATE TABLE sqlverify_t.p (id int PRIMARY KEY, v text)",
                "INSERT INTO sqlverify_t.p VALUES (1, 'a'), (2, 'b'), (3, 'c')",
                "CREATE TABLE sqlverify_t.c (id int, p_id int)",
                "CREATE TABLE sqlverify_t2.p (id int PRIMARY KEY, v text)",
                "INSERT INTO sqlverify_t2.p VALUES (1, 'old')",
                "CREATE TABLE sqlverify_t2.c (id int, p_id int REFERENCES sqlverify_t2.p (id), extra int)",
                "INSERT INTO sqlverify_t2.c VALUES (10, 1, 0)",
                "CREATE VIEW sqlverify_t.v AS SELECT id, v FROM sqlverify_t.p",
                "CREATE VIEW sqlverify_t2.v AS SELECT id, v FROM sqlverify_t2.p"):
        r = pg.run(sql)
        assert r.ok, r.error
    base = URL.split("?")[0]
    try:
        code = cli.main(["--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
                         "--source-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                         "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--objects", "views",
                         "--copy-rows", "--out", str(tmp_path / "out")])
        assert code == 0
        res = json.load(open(tmp_path / "out" / "report.json"))
        states = {t["table"]: t for t in res["rows"]["tables"]}
        assert states["p"]["status"] == "identical" and states["p"]["rows_copied"] == 3
        assert states["c"]["status"] == "columns differ"
        assert [o["verdict"] for o in res["objects"] if o["name"] == "v"] == ["SAME ON n"]
        assert pg.run("SELECT count(*) FROM sqlverify_t2.c").rows == [[1]]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


# ---------------------------------------------------------------- phase 1: name mapping, live

MAPPING = """[schemas]
sqlverify_t = "sqlverify_t2"

[tables]
t = "t_renamed"

[views]
v = "v_renamed"

[functions]
f = "f_renamed"
nowhere = "f_renamed"
"""


def _mapping_estate(pg) -> None:
    for sql in ("CREATE SCHEMA sqlverify_t2",
                "CREATE TABLE sqlverify_t.t (id int PRIMARY KEY, v text)",
                "INSERT INTO sqlverify_t.t VALUES (1, 'a'), (2, 'b'), (3, NULL)",
                "CREATE TABLE sqlverify_t2.t_renamed (id int PRIMARY KEY, v text)",
                "CREATE VIEW sqlverify_t.v AS SELECT id, v FROM sqlverify_t.t",
                "CREATE VIEW sqlverify_t2.v_renamed AS SELECT id, v FROM sqlverify_t2.t_renamed",
                "CREATE FUNCTION sqlverify_t.f(p_id int) RETURNS text LANGUAGE sql AS "
                "$$ SELECT v FROM sqlverify_t.t WHERE id = p_id $$",
                "CREATE FUNCTION sqlverify_t2.f_renamed(p_id int) RETURNS text LANGUAGE sql AS "
                "$$ SELECT v FROM sqlverify_t2.t_renamed WHERE id = p_id $$"):
        r = pg.run(sql)
        assert r.ok, r.error


def test_a_mapping_file_pairs_renamed_tables_views_and_functions(pg, tmp_path, capsys):
    """Another schema name and renamed objects: the rows are copied into the renamed table and checked there, the
    renamed view and function are compared, and the entry that matches nothing is reported (on standard error and
    in the report), never applied."""
    from sqlverify import cli
    _mapping_estate(pg)
    mp = tmp_path / "map.toml"
    mp.write_text(MAPPING)
    base = URL.split("?")[0]
    try:
        code = cli.main(["--source", base + "?schema=sqlverify_t", "--target", base,
                         "--source-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                         "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows",
                         "--mapping", str(mp), "--out", str(tmp_path / "out")])
        err = capsys.readouterr().err
        assert code == 0, err
        assert "[functions] nowhere = f_renamed: not applied: source: matches nothing" in err
        res = json.load(open(tmp_path / "out" / "report.json"))
        assert res["target"]["schemas"] == ["sqlverify_t2"]
        states = {t["table"]: t for t in res["rows"]["tables"]}
        assert states["t"]["status"] == "identical" and states["t"]["rows_copied"] == 3
        objs = {o["name"]: o for o in res["objects"]}
        assert objs["v"]["verdict"] == "SAME ON n" and objs["v"]["paired_by"] == "mapping file"
        assert objs["f"]["verdict"] == "NO DIFFERENCE IN n CALLS" and objs["f"]["target"] == "sqlverify_t2.f_renamed"
        assert res["mapping"]["not_applied"] == 1
        assert pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[3]]
        md = open(tmp_path / "out" / "report.md").read()
        assert "## Mapping file" in md and "| [tables] | t | t_renamed | applied |" in md
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


def test_without_the_mapping_file_the_renamed_objects_are_unmatched_with_their_nearest_name(pg, tmp_path,
                                                                                             capsys):
    from sqlverify import cli
    _mapping_estate(pg)
    base = URL.split("?")[0]
    try:
        code = cli.main(["--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
                         "--source-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                         "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--plan-only",
                         "--out", str(tmp_path / "out")])
        assert code == 0
        res = json.load(open(tmp_path / "out" / "report.json"))
        src = {x["name"]: x["nearest"] for x in res["unmatched"]["source_only"]}
        tgt = {x["name"]: x["nearest"] for x in res["unmatched"]["target_only"]}
        assert src == {"t": "t_renamed", "v": "v_renamed", "f": "sqlverify_t2.f_renamed"}, src
        assert tgt == {"t_renamed": "t", "v_renamed": "v", "sqlverify_t2.f_renamed": "f"}, tgt
        assert "## Unmatched objects" in capsys.readouterr().out
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_t2 CASCADE")


def test_the_catalog_reads_parameter_defaults_and_the_schemas(pg):
    r = pg.run("CREATE FUNCTION sqlverify_t.g(a numeric, b numeric DEFAULT 1, c text DEFAULT 'x') RETURNS numeric "
               "LANGUAGE sql AS $$ SELECT a * b $$")
    assert r.ok, r.error
    fn = [f for f in pg.catalog(["sqlverify_t"]).functions if f.name == "g"][0]
    assert [p.has_default for p in fn.params] == [False, True, True]
    assert "sqlverify_t" in pg.schema_names() and "pg_catalog" not in pg.schema_names()
