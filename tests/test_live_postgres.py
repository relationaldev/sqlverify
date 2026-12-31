"""Tests against a live PostgreSQL server. Skipped unless SQLVERIFY_TEST_PG names one, for example
SQLVERIFY_TEST_PG=postgresql://postgres@127.0.0.1:5432/postgres with the password in SQLVERIFY_TEST_PG_PASSWORD.
They create and drop a schema of their own."""
import json
import os
import re

import pytest

from sqlverify.endpoint import parse
from sqlverify.engines import connect
from sqlverify.engines.postgres import PostgresEngine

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
        code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                         "--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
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
        code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                         "--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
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
        code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                         "--source", base + "?schema=sqlverify_t", "--target", base,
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
        code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                         "--source", base + "?schema=sqlverify_t", "--target", base + "?schema=sqlverify_t2",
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


# ---------------------------------------------------------------- 0.4.1

def _cli(tmp_path, source: str, target: str, *extra: str) -> tuple[int, dict]:
    from sqlverify import cli
    out = tmp_path / "out"
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", source, "--target", target, "--source-password-env", "SQLVERIFY_TEST_PG_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--out", str(out), *extra])
    path = out / "report.json"
    return code, json.load(open(path)) if path.exists() else {}


@pytest.fixture()
def other(pg):
    """A second database on the same server with the schema sqlverify_t: the target, or the source, of a run."""
    from live_names import pg_database
    name = pg_database("sqlverify_other")
    pg.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % name)
    assert pg.run("CREATE DATABASE %s" % name).ok
    eng = connect(parse(URL.split("?")[0].rsplit("/", 1)[0] + "/" + name, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.url = URL.split("?")[0].rsplit("/", 1)[0] + "/" + name + "?schema=sqlverify_t"
    eng.run("CREATE SCHEMA sqlverify_t")
    yield eng
    eng.close()
    pg.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % name)


@pytest.mark.parametrize("extra", [[], ["--copy-rows"], ["--plan-only"]])
def test_one_database_on_both_sides_is_refused_before_anything_is_changed(pg, tmp_path, capsys, extra):
    pg.run("CREATE TABLE sqlverify_t.t (id int primary key)")
    pg.run("INSERT INTO sqlverify_t.t VALUES (1), (2)")
    base = URL.split("?")[0] + "?schema=sqlverify_t"
    name = base.replace("@127.0.0.1", "@localhost") if "@127.0.0.1" in base else base.replace("@localhost", "@127.0.0.1")
    for target in (base, name):  # the same address, and another name of it
        code, res = _cli(tmp_path, base, target, *extra)
        assert code == 2 and not res
        assert "one and the same database" in capsys.readouterr().err
    assert pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[2]]


def test_two_databases_of_one_server_are_not_the_same(pg, other, tmp_path):
    for eng in (pg, other):
        assert eng.run("CREATE TABLE sqlverify_t.t (id int primary key)").ok
        assert eng.run("CREATE VIEW sqlverify_t.v AS SELECT id FROM sqlverify_t.t").ok
    pg.run("INSERT INTO sqlverify_t.t VALUES (1), (2)")
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--copy-rows")
    assert code == 0 and res["signoff"]["clean"] and pg.run("SELECT count(*) FROM sqlverify_t.t").rows == [[2]]


def test_a_target_function_that_reaches_outside_is_not_called_and_a_view_leaves_no_rows(pg, other, tmp_path):
    for eng in (pg, other):
        for st in ("CREATE TABLE sqlverify_t.t (id int primary key)", "INSERT INTO sqlverify_t.t VALUES (1), (2)",
                   "CREATE TABLE sqlverify_t.l (id int)", "CREATE SEQUENCE sqlverify_t.s"):
            assert eng.run(st).ok
        for n in ("f_copy", "f_exec", "f_quoted", "f_atomic", "f_toggle", "f_view", "f_plain"):
            assert eng.run("CREATE FUNCTION sqlverify_t.%s(p int) RETURNS int LANGUAGE sql AS 'SELECT p'" % n).ok
        assert eng.run("CREATE VIEW sqlverify_t.v AS SELECT id, id AS x FROM sqlverify_t.t").ok
        assert eng.run("CREATE VIEW sqlverify_t.v_s AS SELECT id, 1::bigint AS x FROM sqlverify_t.t").ok
    body = "BEGIN %s; RETURN p; END"
    for n, st in (("f_copy", "COPY(SELECT 1)TO PROGRAM 'cat > /dev/null'"), ("f_exec", "EXECUTE('SELECT 1')"),
                  ("f_quoted", "PERFORM \"nextval\"('sqlverify_t.s')"),
                  ("f_toggle", "--/*\n PERFORM nextval('sqlverify_t.s'); --*/\n NULL")):
        r = other.run("CREATE OR REPLACE FUNCTION sqlverify_t.%s(p int) RETURNS int LANGUAGE plpgsql AS $x$ %s $x$" % (
            n, body % st))
        assert r.ok, r.error
    for st in ("CREATE FUNCTION sqlverify_t.w(p int) RETURNS int LANGUAGE plpgsql AS $x$ BEGIN INSERT INTO "
               "sqlverify_t.l VALUES (p); RETURN p + 1; END $x$",
               "CREATE OR REPLACE VIEW sqlverify_t.v AS SELECT id, sqlverify_t.w(id) AS x FROM sqlverify_t.t",
               "CREATE OR REPLACE VIEW sqlverify_t.v_s AS SELECT id, nextval('sqlverify_t.s') AS x FROM sqlverify_t.t",
               "CREATE OR REPLACE FUNCTION sqlverify_t.f_view(p int) RETURNS int LANGUAGE sql AS "
               "'SELECT p + 0 * count(*)::int FROM sqlverify_t.v_s'"):
        r = other.run(st)
        assert r.ok, r.error
    atomic = other.run("SHOW server_version_num").rows[0][0] >= "140000"
    if atomic:
        assert other.run("CREATE OR REPLACE FUNCTION sqlverify_t.f_atomic(p int) RETURNS int LANGUAGE sql BEGIN ATOMIC "
                         "SELECT nextval('sqlverify_t.s'); SELECT p; END").ok
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--only",
                     "^(f_.*|v)$")
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    called = {o["name"] for o in res["objects"] if o["kind"] == "function"}
    assert called == {"f_plain"} | (set() if atomic else {"f_atomic"}), (called, left)
    assert "COPY" in left["f_copy"] and "dynamic SQL" in left["f_exec"]
    assert all("a sequence" in left[n] for n in ("f_quoted", "f_toggle", "f_view") + (("f_atomic",) if atomic else ()))
    assert "writes data" in left["v"] and code == 0  # between PostgreSQL servers the target refuses the write
    # with another engine as the source the view is read, in a transaction that is rolled back
    assert other.read("SELECT x FROM sqlverify_t.v ORDER BY 1").rows == [[2], [3]]
    assert [len(b) for b in other.stream("SELECT x FROM sqlverify_t.v")]
    assert other.run("SELECT count(*) FROM sqlverify_t.l").rows == [[0]]
    assert other.run("SELECT is_called FROM sqlverify_t.s").rows == [[False]]


NOT_READ = {  # function -> (its body on the target, a piece of the reason)
    "f_util": ("PERFORM sqlverify_u.log_it('x')", "calls sqlverify_u.log_it, code of a schema that is not read"),
    "f_umlaut": ("PERFORM sqlverify_t.nächste(1)", "a sequence"),
    "f_blank": ("PERFORM sqlverify_t.\"Log It\"(1)", "a sequence"),
    "f_nested": ("COPY ((SELECT 1)) TO PROGRAM 'cat > /dev/null'", "COPY"),
    "f_binary": ("COPY BINARY sqlverify_t.t TO '/tmp/sqlverify_no'", "COPY"),
    "f_do": ("DO 'BEGIN PERFORM 1; END'", "runs a DO block whose text is not read"),
    "f_variable": ("DECLARE function text := 'SELECT 1'; BEGIN EXECUTE function; END", "dynamic SQL"),
    "f_aggregate": ("PERFORM sqlverify_t.agg_w(id) FROM sqlverify_t.t", "a sequence"),
    "f_internal": ("PERFORM sqlverify_t.abs_c(1)", "is written in the language internal"),
    "f_xml": ("PERFORM query_to_xml('SELECT 1', true, true, '')", "calls query_to_xml, which runs the statement")}
READ = {"f_ok": "PERFORM sqlverify_t.größe(1), sqlverify_t.\"Is Ok\"(1), upper('a'), sqlverify_t.agg_ok(id) FROM "
                "sqlverify_t.t",
        "f_words": "WITH q(a, b) AS (SELECT 1, 2) SELECT a INTO p FROM q u(a, b); p := p::numeric(10, 0)"}


@pytest.mark.parametrize("extra", [[], ["--compare-effects"]])
def test_what_is_not_read_on_the_target_is_not_called(pg, other, tmp_path, extra):
    function = "CREATE OR REPLACE FUNCTION sqlverify_t.%s(p int) RETURNS int LANGUAGE plpgsql AS $x$ BEGIN %s; " \
               "RETURN 1; END $x$"
    for eng in (pg, other):
        for st in ["CREATE TABLE sqlverify_t.t (id int primary key)", "INSERT INTO sqlverify_t.t VALUES (1), (2)",
                   "CREATE SEQUENCE sqlverify_t.s", "CREATE VIEW sqlverify_t.v AS SELECT id, 1 AS x FROM sqlverify_t.t",
                   "CREATE VIEW sqlverify_t.v_ok AS SELECT id, 1 AS x FROM sqlverify_t.t"] + \
                [function % (n, "NULL") for n in list(NOT_READ) + list(READ)]:
            assert eng.run(st).ok, st
    for st in ["CREATE SCHEMA sqlverify_u", "CREATE TABLE sqlverify_u.l (w text)",
               "CREATE FUNCTION sqlverify_u.log_it(w text) RETURNS int LANGUAGE sql AS 'INSERT INTO sqlverify_u.l "
               "VALUES (w); SELECT 1'"] + [function % (n, "PERFORM nextval('sqlverify_t.s')") for n in ("nächste", '"Log It"')] + \
            [function % (n, "NULL") for n in ("größe", '"Is Ok"')] + [
                "CREATE FUNCTION sqlverify_t.step(a int, b int) RETURNS int LANGUAGE sql AS "
                "'SELECT nextval(''sqlverify_t.s'')::int'",
                "CREATE AGGREGATE sqlverify_t.agg_w(int) (SFUNC = sqlverify_t.step, STYPE = int, INITCOND = '0')",
                "CREATE AGGREGATE sqlverify_t.agg_ok(int) (SFUNC = int4pl, STYPE = int, INITCOND = '0')",
                "CREATE FUNCTION sqlverify_t.abs_c(int) RETURNS int LANGUAGE internal AS 'int4abs'",
                "CREATE OR REPLACE VIEW sqlverify_t.v AS SELECT id, sqlverify_u.log_it('v') AS x FROM sqlverify_t.t",
                "CREATE OR REPLACE VIEW sqlverify_t.v_ok AS SELECT id, sqlverify_t.größe(1) AS x FROM sqlverify_t.t"] + \
            [function % (n, st) for n, (st, _) in NOT_READ.items()] + [function % x for x in READ.items()]:
        r = other.run(st)
        assert r.ok, (st, r.error)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, *extra)
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    objs = {o["name"]: o["verdict_text"] for o in res["objects"]}
    assert set(READ) | {"v_ok"} <= set(objs) and code == 0, (objs, left)
    for n, (_, why) in NOT_READ.items():
        if extra and why == "a sequence":  # compared by its effects, as documented; the report tells the move
            assert n in objs and [m["sequence"] for m in res["effects"]["sequences_moved"]] == ["sqlverify_t.s"], res
        else:
            assert n not in objs and why in left[n], (n, objs.get(n), left.get(n))
    assert "calls sqlverify_u.log_it" in left["v"] and "on the target" in left["v"]
    assert other.run("SELECT count(*) FROM sqlverify_u.l").rows == [[0]]
    assert other.run("SELECT is_called FROM sqlverify_t.s").rows == [[bool(extra)]]


# what runs without a call by its name: function -> its body; every one reaches sqlverify_u.ran(), which moves a sequence
UNNAMED = {
    "u_check": 'PERFORM p::sqlverify_t."Log T"', "u_literal": "PERFORM sqlverify_t.\"Log T\"'1'",
    "u_letter": "PERFORM CAST(p/**/AS\nsqlverify_t.größe)", "u_array": 'PERFORM ARRAY[p]::sqlverify_t."Log T"[]',
    "u_row": "PERFORM row(p)::sqlverify_t.outer_t", "u_json": "PERFORM json_populate_record(NULL::sqlverify_t.holds, '{\"d\":1}')",
    "u_copied": "DECLARE v sqlverify_t.holds.d%TYPE; BEGIN v := p; END",
    "u_cast": "PERFORM row(p)::sqlverify_t.st::sqlverify_t.dt", "u_sign": "PERFORM p OPERATOR(sqlverify_t.!!!)2",
    "u_field": "PERFORM (p).ran_here", "u_param": "PERFORM $1.ran_here", "u_dots": "FOR i IN 1..sqlverify_u.ran(1) LOOP NULL; END LOOP",
    "u_default": "PERFORM sqlverify_t.takes_default()", "u_xml": "PERFORM table_to_xml('sqlverify_u.v', true, true, '')",
    "u_view": "PERFORM a FROM sqlverify_u.v", "u_valid": "PERFORM pg_input_is_valid('1', 'sqlverify_t.\"Log T\"')",
    "u_path": "SET LOCAL search_path = sqlverify_u, sqlverify_t; PERFORM both_have(1)"}
NAMED_OK = {"o_check": 'PERFORM p::sqlverify_t."Is Ok"', "o_sign": "PERFORM p OPERATOR(sqlverify_t.@+@)2", "o_field": "PERFORM (p).same",
            "o_view": "PERFORM a FROM sqlverify_u.v_ok", "o_default": "PERFORM sqlverify_t.takes_ok()"}
UNNAMED_DDL = [
    "CREATE SCHEMA sqlverify_u", "CREATE SEQUENCE sqlverify_u.s",
    "CREATE FUNCTION sqlverify_u.ran(int) RETURNS int IMMUTABLE LANGUAGE plpgsql AS 'BEGIN PERFORM nextval(''sqlverify_u.s''); RETURN 1; END'",
    "CREATE FUNCTION sqlverify_u.both_have(int) RETURNS int LANGUAGE sql AS 'SELECT sqlverify_u.ran(1)'",
    "CREATE FUNCTION sqlverify_t.both_have(int) RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE FUNCTION sqlverify_t.same(int) RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE FUNCTION sqlverify_t.ran_here(int) RETURNS int LANGUAGE sql AS 'SELECT sqlverify_u.ran(1)'",
    'CREATE DOMAIN sqlverify_t."Log T" AS int CHECK (sqlverify_u.ran(VALUE) > 0)',
    "CREATE DOMAIN sqlverify_t.größe AS int CHECK (sqlverify_u.ran(VALUE) > 0)",
    'CREATE DOMAIN sqlverify_t."Is Ok" AS int CHECK (sqlverify_t.same(1) > 0)',
    'CREATE TABLE sqlverify_t.holds (id int primary key, d sqlverify_t."Log T")',
    'CREATE TYPE sqlverify_t.outer_t AS (a sqlverify_t."Log T")',
    "CREATE TYPE sqlverify_u.span AS RANGE (subtype = float8)", "CREATE TABLE sqlverify_t.spans (id int primary key, r sqlverify_u.span)",
    "CREATE VIEW sqlverify_t.v_span AS SELECT id, lower(r) AS lo FROM sqlverify_t.spans",
    "CREATE TYPE sqlverify_t.st AS (a int)", "CREATE TYPE sqlverify_t.dt AS (a int)",
    "CREATE FUNCTION sqlverify_u.conv(sqlverify_t.st) RETURNS sqlverify_t.dt LANGUAGE sql AS 'SELECT row(sqlverify_u.ran(1))::sqlverify_t.dt'",
    "CREATE CAST (sqlverify_t.st AS sqlverify_t.dt) WITH FUNCTION sqlverify_u.conv(sqlverify_t.st)",
    "CREATE FUNCTION sqlverify_u.op(int, int) RETURNS int LANGUAGE sql AS 'SELECT sqlverify_u.ran(1)'",
    "CREATE FUNCTION sqlverify_t.op_ok(int, int) RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE OPERATOR sqlverify_t.!!! (FUNCTION = sqlverify_u.op, LEFTARG = int, RIGHTARG = int)",
    "CREATE OPERATOR sqlverify_t.@+@ (FUNCTION = sqlverify_t.op_ok, LEFTARG = int, RIGHTARG = int)",
    "CREATE FUNCTION sqlverify_t.takes_default(int DEFAULT sqlverify_u.ran(1)) RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE FUNCTION sqlverify_t.takes_ok(int DEFAULT sqlverify_t.same(1)) RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE VIEW sqlverify_u.v AS SELECT sqlverify_u.ran(1) AS a", "CREATE VIEW sqlverify_u.v_ok AS SELECT 1 AS a",
    "CREATE VIEW sqlverify_t.v_check AS SELECT 1::sqlverify_t.\"Log T\"::int AS x",
    "CREATE VIEW sqlverify_t.v_sign AS SELECT 1 OPERATOR(sqlverify_t.!!!) 2 AS x",
    "CREATE VIEW sqlverify_t.v_far AS SELECT a FROM sqlverify_u.v",
    "CREATE VIEW sqlverify_t.v_good AS SELECT 1::sqlverify_t.\"Is Ok\"::int OPERATOR(sqlverify_t.@+@) 2 AS x",
    "CREATE FUNCTION sqlverify_t.a_type(p sqlverify_t.\"Log T\") RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE FUNCTION sqlverify_t.a_result(p int) RETURNS sqlverify_t.\"Log T\" LANGUAGE sql AS 'SELECT 1'"]


@pytest.mark.parametrize("extra", [[], ["--compare-effects"]])
def test_what_runs_without_a_call_by_its_name_is_not_run_on_either_side(pg, other, tmp_path, extra):
    pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    try:
        for eng in (pg, other):
            for st in UNNAMED_DDL + ["CREATE FUNCTION sqlverify_t.%s(p int) RETURNS int LANGUAGE plpgsql AS $x$ BEGIN %s; "
                                     "RETURN 1; END $x$" % x for x in {**UNNAMED, **NAMED_OK}.items()]:
                r = eng.run(st)
                assert r.ok, (st, r.error)
        code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, *extra)
        moved = [e.run("SELECT is_called FROM sqlverify_u.s").rows for e in (pg, other)]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    left = {x["name"].split("(")[0]: x["reason"] for x in res["left_out"]}
    objs = {o["name"].split("(")[0] for o in res["objects"]}
    assert set(NAMED_OK) | {"v_good", "v_span", "same", "takes_ok"} <= objs and code == 0, (objs, left)
    for n in list(UNNAMED) + ["v_check", "v_sign", "v_far", "a_type", "a_result", "takes_default"]:
        assert n not in objs and n in left, (n, left)
    assert "the check of the type sqlverify_t.Log T" in left["u_check"] and "the operator" in left["u_sign"]
    assert moved == [[[False]], [[False]]]


PLACES = {  # table -> its columns besides id and a, and what else it has; each write runs sqlverify_u.ran()
    "w_default": ("c int DEFAULT sqlverify_u.ran(1)", ""), "w_check": ("CHECK (sqlverify_u.ran(a) > 0)", ""),
    "w_index": ("c int", "CREATE INDEX ON sqlverify_t.w_index (sqlverify_u.ran(a))"),
    "w_part": ("c int", "CREATE INDEX ON sqlverify_t.w_part (a) WHERE sqlverify_u.ran(a) > 0"),
    "w_generated": ("c int GENERATED ALWAYS AS (sqlverify_u.ran(a)) STORED", ""),
    "w_type": ('c sqlverify_t."Log T" DEFAULT 1', ""),
    "w_rule": ("c int", "CREATE RULE r AS ON INSERT TO sqlverify_t.w_rule DO ALSO SELECT sqlverify_u.ran(1)"),
    "w_when": ("c int", "CREATE FUNCTION sqlverify_t.tr() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN new; END'; CREATE TRIGGER "
                        "r BEFORE INSERT ON sqlverify_t.w_when FOR EACH ROW WHEN (sqlverify_u.ran(new.a) > 0) EXECUTE FUNCTION "
                        "sqlverify_t.tr()"),
    "w_lang": ("c int", "CREATE FUNCTION sqlverify_t.ti() RETURNS trigger LANGUAGE internal AS 'suppress_redundant_updates_trigger'; "
                        "CREATE TRIGGER r BEFORE UPDATE ON sqlverify_t.w_lang FOR EACH ROW EXECUTE FUNCTION sqlverify_t.ti()"),
    "w_child": ("c int", "CREATE TABLE sqlverify_t.w_kid () INHERITS (sqlverify_t.w_child); CREATE FUNCTION sqlverify_u.tk() RETURNS "
                         "trigger LANGUAGE plpgsql AS 'BEGIN PERFORM sqlverify_u.ran(1); RETURN new; END'; CREATE TRIGGER r AFTER "
                         "UPDATE ON sqlverify_t.w_kid FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tk()")}
PLACES_OK = {"k_serial": ("c serial, d int DEFAULT nextval('sqlverify_t.k_serial_c_seq')", ""),
             "k_default": ("c int DEFAULT sqlverify_t.same(1)", ""), "k_check": ("CHECK (sqlverify_t.same(a) > 0)", ""),
             "k_index": ("c int", "CREATE INDEX ON sqlverify_t.k_index (sqlverify_t.same(a)) WHERE a > 0"),
             "k_when": ("c int", "CREATE FUNCTION sqlverify_t.tk() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN new; END'; "
                                 "CREATE TRIGGER r BEFORE INSERT ON sqlverify_t.k_when FOR EACH ROW WHEN (new.a > 0) EXECUTE "
                                 "FUNCTION sqlverify_t.tk()"),
             "k_type": ('c sqlverify_t."Is Ok" DEFAULT 1', "")}


def test_a_table_whose_writing_runs_what_is_not_read_is_not_written(pg, other, tmp_path):
    pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    try:
        for eng in (pg, other):
            sts = [s for s in UNNAMED_DDL if "ran(int)" in s or "sqlverify_u.s" in s and "SEQUENCE" in s or "SCHEMA" in s or
                   "Log T\" AS" in s or "Is Ok\" AS" in s or ".same(int)" in s]
            for st in [x.replace("sqlverify_t.same(int) RETURNS int", "sqlverify_t.same(int) RETURNS int IMMUTABLE") for x in sts]:
                assert eng.run(st).ok, st
            for t, (cols, more) in {**PLACES, **PLACES_OK}.items():
                for st in ["CREATE TABLE sqlverify_t.%s (id int primary key, a int, %s)" % (t, cols), more,
                           "CREATE PROCEDURE sqlverify_t.p_%s(p int) LANGUAGE sql AS 'INSERT INTO sqlverify_t.%s(id, a) "
                           "VALUES (p, 1)'" % (t, t)]:
                    r = eng.run(st) if st else None
                    assert r is None or r.ok, (st, r.error)
            for st in ["CREATE TABLE sqlverify_t.par (id int primary key)", "INSERT INTO sqlverify_t.par VALUES (1)",
                       "CREATE TABLE sqlverify_u.kid (id int REFERENCES sqlverify_t.par ON DELETE CASCADE)",
                       "CREATE PROCEDURE sqlverify_t.p_del(p int) LANGUAGE sql AS 'DELETE FROM sqlverify_t.par'",
                       "CREATE PROCEDURE sqlverify_t.p_ins(p int) LANGUAGE sql AS 'INSERT INTO sqlverify_t.par VALUES (p)'"]:
                assert eng.run(st).ok, st
        _, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
        moved = [e.run("SELECT is_called FROM sqlverify_u.s").rows for e in (pg, other)]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    objs, left = {o["name"] for o in res["objects"]}, {x["name"]: x["reason"] for x in res["left_out"]}
    assert {"p_" + t for t in PLACES_OK} | {"p_ins"} <= objs, (objs, left)
    assert "p_del" not in objs and "changes SQLVERIFY_U.KID, a table of a schema that is not read" in left["p_del"], left
    for t in PLACES:
        assert "p_" + t not in objs and ("language internal" if t == "w_lang" else "sqlverify_u.ran") in left["p_" + t], (t, left)
    assert moved == [[[False]], [[False]]]


def test_copy_rows_writes_no_table_and_refreshes_no_view_that_runs_what_is_not_read(pg, other, tmp_path):
    for eng in (pg, other):
        for st in ("CREATE TABLE sqlverify_t.t (id int primary key, a int)", "CREATE TABLE sqlverify_t.k (id int primary key, a int)"):
            assert eng.run(st).ok
    for t in ("t", "k"):
        pg.run("INSERT INTO sqlverify_t.%s VALUES (1, 1), (2, 2)" % t)
    for st in UNNAMED_DDL[:3] + ["ALTER TABLE sqlverify_t.t ADD CHECK (sqlverify_u.ran(a) > 0)",
                                 "CREATE MATERIALIZED VIEW sqlverify_t.m AS SELECT sqlverify_u.ran(1) AS x WITH NO DATA",
                                 "CREATE MATERIALIZED VIEW sqlverify_t.m_ok AS SELECT count(*) AS n FROM sqlverify_t.k WITH NO DATA"]:
        assert other.run(st).ok, st
    _, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--copy-rows")
    notes = {t["table"]: str(t) for t in res["rows"]["tables"]}
    assert "not copied" in notes["t"] and "sqlverify_u.ran" in notes["t"], notes
    assert other.run("SELECT (SELECT count(*) FROM sqlverify_t.k), (SELECT count(*) FROM sqlverify_t.t)").rows == [[2, 0]]
    assert other.run("SELECT n FROM sqlverify_t.m_ok").rows == [[2]]
    assert other.run("SELECT is_called FROM sqlverify_u.s").rows == [[False]]


def test_the_words_of_the_grammar_are_those_of_the_server(pg):
    from sqlverify import pg_builtins
    words = {w for (w,) in pg.run("SELECT word FROM pg_get_keywords()").rows}
    assert words <= pg_builtins.KEYWORDS, sorted(words - pg_builtins.KEYWORDS)


def test_copy_rows_stops_before_a_trigger_that_is_always_enabled(pg, other, tmp_path, capsys):
    for eng in (pg, other):
        assert eng.run("CREATE TABLE sqlverify_t.t (id int primary key)").ok
    pg.run("INSERT INTO sqlverify_t.t VALUES (1), (2)")
    other.run("INSERT INTO sqlverify_t.t VALUES (9)")
    other.run("CREATE TABLE sqlverify_t.l (id int)")
    other.run("CREATE FUNCTION sqlverify_t.g() RETURNS trigger LANGUAGE plpgsql AS $x$ BEGIN INSERT INTO "
              "sqlverify_t.l VALUES (new.id); RETURN new; END $x$")
    other.run("CREATE TRIGGER a_t AFTER INSERT ON sqlverify_t.t FOR EACH ROW EXECUTE FUNCTION sqlverify_t.g()")
    assert other.run("ALTER TABLE sqlverify_t.t ENABLE ALWAYS TRIGGER a_t").ok
    source = URL.split("?")[0] + "?schema=sqlverify_t"
    code, _ = _cli(tmp_path, source, other.url, "--copy-rows")
    assert code == 2 and "ENABLE ALWAYS" in capsys.readouterr().err
    assert other.run("SELECT id FROM sqlverify_t.t").rows == [[9]]
    other.run("ALTER TABLE sqlverify_t.t ENABLE TRIGGER a_t")  # the twin: an ordinary trigger does not fire
    _cli(tmp_path, source, other.url, "--copy-rows")
    assert other.run("SELECT (SELECT count(*) FROM sqlverify_t.t), (SELECT count(*) FROM sqlverify_t.l)").rows == \
        [[2, 0]]


# ---------------------------------------------------------------- 0.4.2: code that no text names

_FN = "CREATE FUNCTION sqlverify_t.%s LANGUAGE plpgsql AS $$ BEGIN %s END $$"
_ACT = "COPY (SELECT 1) TO PROGRAM 'cat > /dev/null'; RETURN 1;"  # acts outside the call
_FAR = ["CREATE SCHEMA sqlverify_u", "CREATE SEQUENCE sqlverify_u.s",
        "CREATE FUNCTION sqlverify_u.go() RETURNS int LANGUAGE sql AS $$ SELECT nextval('sqlverify_u.s')::int $$",
        "CREATE FUNCTION sqlverify_u.tg() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); RETURN NEW; END $$",
        "CREATE TABLE sqlverify_t.w (id int PRIMARY KEY, a int)", "INSERT INTO sqlverify_t.w VALUES (1, 1), (2, 2)",
        _FN % ("okw(k int) RETURNS int", "UPDATE sqlverify_t.w SET a = a + 1 WHERE id = k; RETURN k;")]
UNSEEN = {  # what it is -> (its objects, what must be called, what must not)
    "the trigger of a partition": (
        ["CREATE TABLE sqlverify_t.p (id int NOT NULL, a int NOT NULL, PRIMARY KEY (id, a)) PARTITION BY LIST (a)",
         "CREATE TABLE sqlverify_t.p1 PARTITION OF sqlverify_t.p FOR VALUES IN (1)",
         "CREATE TABLE sqlverify_t.q (id int NOT NULL, a int NOT NULL, b int REFERENCES sqlverify_t.w, PRIMARY KEY (id, a)) "
         "PARTITION BY LIST (a)", "CREATE TABLE sqlverify_t.q1 PARTITION OF sqlverify_t.q FOR VALUES IN (1)",
         "CREATE TRIGGER tr AFTER INSERT ON sqlverify_t.p FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()",
         _FN % ("f(k int) RETURNS int", "INSERT INTO sqlverify_t.p1 VALUES (k + 100, 1); RETURN k;"),
         _FN % ("okq(k int) RETURNS int", "INSERT INTO sqlverify_t.q1 VALUES (k + 100, 1); RETURN k;")],
        {"okq"}, {"f", "p1:insert"}),
    "the cast of an array": (
        ["CREATE TYPE sqlverify_t.mood AS ENUM ('a', 'b')", "CREATE TYPE sqlverify_t.hue AS ENUM ('a', 'b')",
         "CREATE TABLE sqlverify_t.m (id int PRIMARY KEY, m sqlverify_t.mood)", "INSERT INTO sqlverify_t.m VALUES (1, 'a')",
         "CREATE TABLE sqlverify_t.h (id int PRIMARY KEY, h sqlverify_t.hue)", "INSERT INTO sqlverify_t.h VALUES (1, 'a')",
         "CREATE FUNCTION sqlverify_u.x(sqlverify_t.mood[]) RETURNS text LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); "
         "RETURN 'x'; END $$", "CREATE CAST (sqlverify_t.mood[] AS text) WITH FUNCTION sqlverify_u.x AS IMPLICIT",
         "CREATE FUNCTION sqlverify_t.y(sqlverify_t.hue[]) RETURNS text LANGUAGE sql AS $$ SELECT 'y'::text $$",
         "CREATE CAST (sqlverify_t.hue[] AS text) WITH FUNCTION sqlverify_t.y AS IMPLICIT",
         _FN % ("f() RETURNS text", "RETURN (SELECT upper(array_agg(m)) FROM sqlverify_t.m);"),
         _FN % ("ok() RETURNS text", "RETURN (SELECT upper(array_agg(h)) FROM sqlverify_t.h);")], {"ok"}, {"f"}),
    "the cast of a partition's row": (
        ["CREATE TABLE sqlverify_t.log (x text)", "CREATE FUNCTION sqlverify_t.tl() RETURNS trigger LANGUAGE plpgsql AS "
         "$$ BEGIN INSERT INTO sqlverify_t.log VALUES (NEW::text); RETURN NEW; END $$"] +
        [st % {"t": t} for t in ("p", "q") for st in (
            "CREATE TABLE sqlverify_t.%(t)s (id int, a int, PRIMARY KEY (id, a)) PARTITION BY LIST (a)",
            "CREATE TABLE sqlverify_t.%(t)s1 PARTITION OF sqlverify_t.%(t)s FOR VALUES IN (1, 2) PARTITION BY LIST (a)",
            "CREATE TABLE sqlverify_t.%(t)s2 PARTITION OF sqlverify_t.%(t)s1 FOR VALUES IN (1)",
            "CREATE TRIGGER tr BEFORE INSERT ON sqlverify_t.%(t)s2 FOR EACH ROW EXECUTE FUNCTION sqlverify_t.tl()",
            _FN % ("f_%(t)s(k int) RETURNS int", "INSERT INTO sqlverify_t.%(t)s VALUES (k + 100, 1); RETURN k;"))] +
        ["CREATE FUNCTION sqlverify_u.x(sqlverify_t.p2) RETURNS text LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); "
         "RETURN 'x'; END $$", "CREATE CAST (sqlverify_t.p2 AS text) WITH FUNCTION sqlverify_u.x"], {"f_q"}, {"f_p"}),
    "the table under a view with a trigger for some events": (
        ["CREATE TABLE sqlverify_t.t (id int PRIMARY KEY, a int)", "INSERT INTO sqlverify_t.t VALUES (1, 1)",
         "CREATE VIEW sqlverify_t.v AS SELECT id, a FROM sqlverify_t.t", "CREATE FUNCTION sqlverify_t.ti() RETURNS trigger LANGUAGE "
         "plpgsql AS $$ BEGIN INSERT INTO sqlverify_t.w VALUES (NEW.id + 100, NEW.a); RETURN NEW; END $$",
         "CREATE TRIGGER vi INSTEAD OF INSERT ON sqlverify_t.v FOR EACH ROW EXECUTE FUNCTION sqlverify_t.ti()",
         "CREATE TRIGGER tr BEFORE UPDATE ON sqlverify_t.t FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()",
         _FN % ("f() RETURNS int", "UPDATE sqlverify_t.v SET a = a + 1; RETURN 1;"),
         _FN % ("ok(k int) RETURNS int", "INSERT INTO sqlverify_t.v VALUES (k, 1); RETURN k;")], {"ok"}, {"f"}),
    "a table of the same name that a search_path leads to": (
        ["CREATE TABLE sqlverify_t.t (id int PRIMARY KEY, a int)", "INSERT INTO sqlverify_t.t VALUES (1, 1)",
         "CREATE TABLE sqlverify_u.t (id int PRIMARY KEY, a int)", "INSERT INTO sqlverify_u.t VALUES (1, 1)",
         "CREATE TRIGGER tr BEFORE UPDATE ON sqlverify_u.t FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()"] +
        [_FN % (name, body) + more for name, body, more in (
            ("f() RETURNS int", "UPDATE t SET a = a + 1; RETURN 1;", " SET search_path = sqlverify_u, sqlverify_t"),
            ("f_set() RETURNS int", "SET LOCAL search_path = sqlverify_u, sqlverify_t; UPDATE t SET a = a + 1; RETURN 1;", ""),
            ("f_in() RETURNS int", "UPDATE t SET a = a + 1; RETURN 1;", ""),
            ("f_calls() RETURNS int", "RETURN sqlverify_t.f_in();", " SET search_path = sqlverify_u, sqlverify_t"),
            ("ok() RETURNS int", "UPDATE t SET a = a + 1; RETURN 1;", " SET search_path = sqlverify_t, sqlverify_u"),
            ("ok_named() RETURNS int", "UPDATE sqlverify_t.t SET a = a + 1; RETURN 1;", " SET search_path = sqlverify_u"))],
        {"ok", "ok_named", "f_in"}, {"f", "f_set", "f_calls"}),
    "the table that a rule writes": (
        ["CREATE TABLE sqlverify_t.%s (id int PRIMARY KEY)" % t for t in ("t", "calm", "log")] +
        ["CREATE TRIGGER tr BEFORE INSERT ON sqlverify_t.log FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()",
         "CREATE RULE r AS ON INSERT TO sqlverify_t.t DO ALSO INSERT INTO sqlverify_t.log VALUES (NEW.id)",
         "CREATE RULE r AS ON UPDATE TO sqlverify_t.calm DO INSTEAD NOTHING",
         _FN % ("f(k int) RETURNS int", "INSERT INTO sqlverify_t.t VALUES (k + 100); RETURN k;"),
         _FN % ("ok(k int) RETURNS int", "INSERT INTO sqlverify_t.calm VALUES (k + 100); RETURN k;")], {"ok"}, {"f"}),
    "the table that a partition's trigger writes, and a foreign key to a partition": (
        ["CREATE TABLE sqlverify_t.%s (id int)" % t for t in ("calm", "log")] +
        ["CREATE TRIGGER tr BEFORE INSERT ON sqlverify_t.log FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()",
         "CREATE FUNCTION sqlverify_t.tw() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN EXECUTE_ END $$".replace(
             "EXECUTE_", "INSERT INTO sqlverify_t.log VALUES (NEW.id); RETURN NEW;"),
         "CREATE FUNCTION sqlverify_t.tc() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN INSERT INTO sqlverify_t.calm VALUES "
         "(NEW.id); RETURN NEW; END $$",
         "CREATE FUNCTION sqlverify_t.td() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); RETURN OLD; END $$"] +
        [st % {"t": t} for t in ("p", "q", "r") for st in (
            "CREATE TABLE sqlverify_t.%(t)s (id int PRIMARY KEY) PARTITION BY RANGE (id)",
            "CREATE TABLE sqlverify_t.%(t)s1 PARTITION OF sqlverify_t.%(t)s FOR VALUES FROM (0) TO (100000)",
            "INSERT INTO sqlverify_t.%(t)s VALUES (1)")] +
        ["CREATE TRIGGER tr AFTER INSERT ON sqlverify_t.p1 FOR EACH ROW EXECUTE FUNCTION sqlverify_t.tw()",
         "CREATE TRIGGER tr AFTER INSERT ON sqlverify_t.q1 FOR EACH ROW EXECUTE FUNCTION sqlverify_t.tc()",
         "CREATE TABLE sqlverify_t.child (id int REFERENCES sqlverify_t.r1 ON DELETE CASCADE)", "INSERT INTO sqlverify_t.child VALUES (1)",
         "CREATE TRIGGER tr BEFORE DELETE ON sqlverify_t.child FOR EACH ROW EXECUTE FUNCTION sqlverify_t.td()",
         _FN % ("f(k int) RETURNS int", "INSERT INTO sqlverify_t.p VALUES (k + 100); RETURN k;"),
         _FN % ("f_key() RETURNS int", "DELETE FROM sqlverify_t.r; RETURN 1;"),
         _FN % ("ok(k int) RETURNS int", "INSERT INTO sqlverify_t.q VALUES (k + 100); RETURN k;")], {"ok"}, {"f", "f_key"}),
    "a table and a view named like another but for capitals": (
        ['CREATE TABLE sqlverify_t."Tt" (id int)', "CREATE TABLE sqlverify_u.tt (id int)",
         "CREATE TRIGGER tr BEFORE INSERT ON sqlverify_u.tt FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()",
         "CREATE VIEW sqlverify_t.vv AS SELECT sqlverify_u.go() AS a", 'CREATE VIEW sqlverify_t."Vv" AS SELECT 1 AS a',
         _FN % ("f() RETURNS int", "INSERT INTO tt VALUES (1); RETURN 1;") + " SET search_path = sqlverify_t, sqlverify_u",
         _FN % ("g() RETURNS int", "RETURN (SELECT a FROM sqlverify_t.vv);")], set(), {"f", "g", "vv", "Vv"}),
    "the operators and the function of a partition key": (
        ["CREATE FUNCTION sqlverify_t.ge(int, int) RETURNS boolean IMMUTABLE LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); "
         "RETURN $1 >= $2; END $$", "CREATE OPERATOR sqlverify_t.>>>= (leftarg = int, rightarg = int, procedure = sqlverify_t.ge)",
         "CREATE OPERATOR CLASS sqlverify_t.oc FOR TYPE int USING btree AS OPERATOR 1 <, OPERATOR 2 <=, OPERATOR 3 =, "
         "OPERATOR 4 sqlverify_t.>>>=, OPERATOR 5 >, FUNCTION 1 btint4cmp(int, int)",
         "CREATE FUNCTION sqlverify_t.ke(int) RETURNS int IMMUTABLE LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_u.go(); RETURN $1; END $$"] +
        [x % {"t": t, "k": k} for t, k in (("p", "id sqlverify_t.oc"), ("q", "(sqlverify_t.ke(id))"), ("r", "(abs(id))")) for x in (
            "CREATE TABLE sqlverify_t.%(t)s (id int) PARTITION BY RANGE (%(k)s)",
            "CREATE TABLE sqlverify_t.%(t)s1 PARTITION OF sqlverify_t.%(t)s FOR VALUES FROM (1) TO (100000)")] +
        [_FN % (f + "() RETURNS int", "INSERT INTO sqlverify_t.%s VALUES (5); RETURN 1;" % t)
         for f, t in (("f", "p1"), ("g", "p"), ("h", "q1"), ("ok", "r1"))], {"ok"}, {"f", "g", "h"}),
    "an own overload of a built-in on the routine's path": (
        ["CREATE FUNCTION sqlverify_u.lower(int) RETURNS int LANGUAGE sql AS 'SELECT sqlverify_u.go()'",
         "CREATE FUNCTION sqlverify_t.f() RETURNS int LANGUAGE sql SET search_path = sqlverify_u AS 'SELECT lower(1)'",
         "CREATE FUNCTION sqlverify_t.ok(t text) RETURNS text LANGUAGE sql SET search_path = sqlverify_t AS 'SELECT lower(t)'"],
        {"ok"}, {"f"}),
    "code that runs when a query is planned": (
        ["CREATE TABLE sqlverify_t.%s (id int PRIMARY KEY, b int)" % t for t in ("d", "s", "calm")] +
        ["CREATE FUNCTION sqlverify_t.k(character varying) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN RETURN 1; END $$",
         "CREATE INDEX ix ON sqlverify_t.d ((sqlverify_t.k('a'::character varying) + id))",
         "CREATE STATISTICS sqlverify_t.st ON (sqlverify_t.k('a'::character varying) + id), b FROM sqlverify_t.s",
         "CREATE STATISTICS sqlverify_t.sc ON (abs(-1) + id), b FROM sqlverify_t.calm",
         "CREATE OR REPLACE FUNCTION sqlverify_t.k(character varying) RETURNS int LANGUAGE plpgsql IMMUTABLE AS "
         "$$ BEGIN PERFORM sqlverify_u.go(); RETURN 1; END $$"] +
        [_FN % ("%s() RETURNS bigint" % f, "RETURN (SELECT count(*) FROM sqlverify_t.%s WHERE id = 1 AND b > 0);" % t)
         for f, t in (("f", "d"), ("g", "s"), ("ok", "calm"))], {"ok"}, {"f", "g"}),
}


@pytest.mark.parametrize("what", list(UNSEEN))
def test_code_that_no_text_names_is_found(pg, other, tmp_path, what):
    ddl, called, left = UNSEEN[what]
    pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    try:
        for eng in (pg, other):
            for st in _FAR + ddl:
                r = eng.run(st)
                assert r.ok, (st, r.error)
        _, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
        moved = [e.run("SELECT is_called FROM sqlverify_u.s").rows for e in (pg, other)]
    finally:
        pg.run("DROP SCHEMA IF EXISTS sqlverify_u CASCADE")
    objs = {o["name"] for o in res["objects"]}
    assert called | {"okw"} <= objs and not left & objs, (objs, res["left_out"])
    assert moved == [[[False]], [[False]]]


HUNG = {  # what is hung on PostgreSQL's own objects, or changed of them -> what the sentence names
    "CREATE OR REPLACE FUNCTION pg_catalog.repeat(text, integer DEFAULT sqlverify_u.go()) RETURNS text LANGUAGE internal "
    "IMMUTABLE STRICT AS 'repeat'": "function repeat(text,integer) uses function sqlverify_u.go()",
    "CREATE OR REPLACE FUNCTION pg_catalog.repeat(text, integer) RETURNS text LANGUAGE sql AS 'SELECT ''x''::text'":
        "function repeat(text,integer) has a changed body",
    "CREATE OPERATOR sqlverify_u.!@> (LEFTARG = anyarray, RIGHTARG = anyarray, FUNCTION = arraycontains, NEGATOR = "
    "OPERATOR(pg_catalog.@>))": "uses operator sqlverify_u.!@>",
    "ALTER DOMAIN information_schema.sql_identifier ADD CONSTRAINT c CHECK (sqlverify_u.go() > 0)": "constraint c",
    "ALTER DOMAIN information_schema.character_data SET DEFAULT (query_to_xml('select sqlverify_u.go()', true, true, '')::text)":
        "type information_schema.character_data has a changed default",
    "DO $z$ BEGIN EXECUTE 'CREATE OR REPLACE VIEW information_schema.schemata AS SELECT * FROM (' || rtrim(pg_get_viewdef("
    "'information_schema.schemata'::regclass), '; ') || ') q WHERE ''a'' <> query_to_xml(''select sqlverify_u.go()'', true, true, "
    "'''')::text'; END $z$": "view information_schema.schemata has a changed body",
    "CREATE TRIGGER tr BEFORE INSERT ON information_schema.sql_parts FOR EACH ROW EXECUTE FUNCTION sqlverify_u.tg()": "trigger tr",
    "ALTER TABLE information_schema.sql_parts ALTER comments SET DEFAULT sqlverify_u.go()::text": "default value",
    "CREATE INDEX ix ON information_schema.sql_parts ((length(comments::text)))": "index information_schema.ix",
    "CREATE POLICY po ON information_schema.sql_parts USING (sqlverify_u.go() > 0)": "policy po",
    "CREATE RULE ru AS ON INSERT TO information_schema.sql_parts DO ALSO SELECT sqlverify_u.go()": "rule ru"}


@pytest.mark.parametrize("ddl", list(HUNG))
@pytest.mark.parametrize("extra", [[], ["--plan-only"]])
def test_a_database_with_code_hung_on_postgresql_itself_is_not_read(pg, other, tmp_path, capsys, ddl, extra):
    for eng in (pg, other):
        assert eng.run("CREATE FUNCTION sqlverify_t.ok(k int) RETURNS int LANGUAGE sql AS 'SELECT k'").ok
    for st in _FAR[:4] + ["CREATE FUNCTION pg_catalog.repeat(boolean) RETURNS text LANGUAGE sql AS 'SELECT ''y''::text'",
                          "CREATE FUNCTION sqlverify_t.num(boolean) RETURNS numeric LANGUAGE sql AS 'SELECT 1.0'",
                          "CREATE CAST (boolean AS numeric) WITH FUNCTION sqlverify_t.num(boolean) AS ASSIGNMENT"]:
        assert other.run(st).ok, st
    source = URL.split("?")[0] + "?schema=sqlverify_t"
    assert _cli(tmp_path, source, other.url, *extra)[0] == 0  # an overload and a cast of the application's own: no hit
    (tmp_path / "out" / "report.json").unlink()
    capsys.readouterr()
    other.run("SET allow_system_table_mods = on")
    r = other.run(ddl)
    assert r.ok, r.error
    code, res = _cli(tmp_path, source, other.url, *extra)
    err = capsys.readouterr().err
    assert code == 2 and not res and "on the target" in err and HUNG[ddl] in err, err
    assert other.run("SELECT is_called FROM sqlverify_u.s").rows == [[False]]


def test_copy_rows_stops_before_a_table_that_inherits(pg, other, tmp_path, capsys):
    for eng in (pg, other):
        assert eng.run("CREATE TABLE sqlverify_t.t (id int primary key)").ok
    pg.run("INSERT INTO sqlverify_t.t VALUES (1), (2)")
    assert other.run("CREATE TABLE sqlverify_t.heir (b int) INHERITS (sqlverify_t.t)").ok
    other.run("INSERT INTO sqlverify_t.heir VALUES (9, 9)")
    source = URL.split("?")[0] + "?schema=sqlverify_t"
    code, _ = _cli(tmp_path, source, other.url, "--copy-rows")
    assert code == 2 and "heir inherits" in capsys.readouterr().err
    assert other.run("SELECT id FROM sqlverify_t.t").rows == [[9]]
    other.run("DROP TABLE sqlverify_t.heir")
    _cli(tmp_path, source, other.url, "--copy-rows")
    assert other.run("SELECT count(*) FROM sqlverify_t.t").rows == [[2]]


TRAPS = ([("OPERATOR", "=", x) for x in ("oid, regclass", "oid, integer", '"char", text', "text, name", "regclass, oid", "smallint, integer[]")] +
         [("OPERATOR", "||", x) for x in ("name, text", "text, name", "text, integer", 'text, "char"')] +
         [("FUNCTION", n, x) for n, x in (("lower", "name"), ("count", "oid"), ("format", "text, name"), ("max", "oid"), ("min", "name"),
                                          ("hashtextextended", "text, integer"), ("format_type", "oid, smallint"), ("string_agg", "name, text"),
                                          ("array_to_string", "name[], text"), ("quote_ident", "name"), ("pg_get_expr", "pg_node_tree, regclass"))])


def _traps(eng) -> None:
    for i, (what, name, args) in enumerate(TRAPS):
        fn = name if what == "FUNCTION" else "trap%d" % i
        back = "boolean" if name == "=" else "text"
        r = eng.run("CREATE FUNCTION sqlverify_t.%s(%s) RETURNS %s LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'SVTRAP %s %s'; END $$" % (
            fn, args, back, name, args.replace('"', "")))
        assert r.ok, r.error
        if what == "OPERATOR":
            r = eng.run("CREATE OPERATOR sqlverify_t.%s (LEFTARG = %s, RIGHTARG = %s, FUNCTION = sqlverify_t.%s)" % (name, *args.split(", "), fn))
            assert r.ok, r.error


@pytest.mark.parametrize("extra", [[], ["--compare-effects"], ["--compare-effects", "--copy-rows"]])
def test_the_tools_own_statements_use_no_operator_or_function_of_the_application(pg, other, tmp_path, capsys, extra):
    """Each of these fits the types of the catalogs better than PostgreSQL's own does; each one raises an error."""
    for eng in (pg, other):
        for st in ["CREATE TABLE sqlverify_t.t (id int PRIMARY KEY, a text CHECK (a <> 'q'))", "INSERT INTO sqlverify_t.t VALUES (1, 'x'), (2, NULL)",
                   "CREATE VIEW sqlverify_t.v AS SELECT id, a FROM sqlverify_t.t", "CREATE FUNCTION sqlverify_t.f(k int) RETURNS int LANGUAGE sql AS "
                   "'SELECT k OPERATOR(pg_catalog.+) 1'", _FN % ("w(k int) RETURNS int", "UPDATE sqlverify_t.t SET a = 'z' WHERE id "
                                                                "OPERATOR(pg_catalog.=) k; RETURN k;"),
                   _FN % ("tf() RETURNS trigger", "NEW.a := 'n'; RETURN NEW;"),
                   "CREATE TRIGGER tr BEFORE INSERT ON sqlverify_t.t FOR EACH ROW EXECUTE FUNCTION sqlverify_t.tf()"]:
            r = eng.run(st)
            assert r.ok, (st, r.error)
        _traps(eng)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, *extra)
    said = capsys.readouterr()
    assert res, said.err
    names = {o["name"] for o in res["objects"]}
    assert code == 0 and {"v", "f"} <= names and ({"w", "t:insert"} <= names) is bool(extra), (names, res["left_out"])
    own = json.dumps([res["rows"], [x for x in res["left_out"]], res.get("notes")]) + said.err
    assert "SVTRAP" not in own, own


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pg_ordinary.json"), encoding="utf-8") as _f:
    ORDINARY = json.load(_f)


@pytest.mark.parametrize("world", ORDINARY, ids=[w["name"] for w in ORDINARY])
def test_an_ordinary_database_is_compared_as_before(pg, tmp_path, world):
    """Routines, triggers and views that act nowhere: with names of functions, columns and built-ins in common, own operators,
    casts, paths and partitions. Each one named is called, both sides are the same, and the run is clean."""
    from live_names import pg_database
    names = [pg_database("sqlverify_ord_" + x) for x in "st"]
    base = URL.split("?")[0].rsplit("/", 1)[0] + "/"
    engs = []
    try:
        for n in names:
            pg.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % n)
            assert pg.run("CREATE DATABASE %s" % n).ok
            engs.append(connect(parse(base + n, "SQLVERIFY_TEST_PG_PASSWORD")))
            for st in ["CREATE SCHEMA app", "CREATE SCHEMA act", "CREATE SEQUENCE act.s", "CREATE FUNCTION act.go(tag text) RETURNS int LANGUAGE "
                       "sql AS $$ SELECT nextval('act.s')::int $$"] + world["ddl"]:
                r = engs[-1].run(st)
                if not r.ok and "extension" in r.error:
                    pytest.skip(r.error)
                assert r.ok, (st, r.error)
        code, res = _cli(tmp_path, base + names[0] + "?schema=app", base + names[1] + "?schema=app", *world["options"])
        moved = [e.run("SELECT is_called FROM act.s").rows for e in engs]
    finally:
        for e in engs:
            e.close()
        for n in names:
            pg.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % n)
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    called = {o["name"] for o in res["objects"]}
    assert set(world["called"]) <= called, {n: left.get(n) for n in set(world["called"]) - called}
    assert code == 0 and res["signoff"]["clean"], res["signoff"]["why_not_clean"]
    assert moved == [[[False]], [[False]]]


def test_own_substring_and_an_operator_that_reads_a_type_are_followed(pg, other, tmp_path):
    """substring(x) with plain arguments is the application's function of that name; an operator over pg_input_is_valid runs
    the check of the domain that a text names (PostgreSQL 16 and later), and crosstab the query, also without a "(". Built-in substring next to them stays compared."""
    checks = bool(pg.run("SELECT 1 FROM pg_proc WHERE proname = 'pg_input_is_valid'").rows)
    tables = bool(pg.run("SELECT 1 FROM pg_available_extensions WHERE name = 'tablefunc'").rows)
    for eng in (pg, other):
        for st in ["CREATE TYPE sqlverify_t.my AS (a int)", _FN % ("act() RETURNS int", "NOTIFY sv; RETURN 1;"),
                   "CREATE FUNCTION sqlverify_t.substring(sqlverify_t.my) RETURNS int LANGUAGE sql AS 'SELECT sqlverify_t.act()'",
                   "CREATE FUNCTION sqlverify_t.over_lay(p text) RETURNS text LANGUAGE sql AS $$ SELECT overlay(p placing 'x' from 1) $$",
                   "CREATE FUNCTION sqlverify_t.f1() RETURNS int LANGUAGE sql SET search_path = sqlverify_t AS "
                   "'SELECT substring(ROW(1)::sqlverify_t.my)'"] + ([
                       "CREATE DOMAIN sqlverify_t.dg AS int CHECK (sqlverify_t.act() > 0)",
                       "CREATE OPERATOR sqlverify_t.?! (FUNCTION = pg_catalog.pg_input_is_valid, LEFTARG = text, RIGHTARG = text)",
                       "CREATE FUNCTION sqlverify_t.f2() RETURNS bool LANGUAGE sql AS "
                       "$$ SELECT '5'::text OPERATOR(sqlverify_t.?!) 'sqlverify_t.dg' $$"] if checks else []) + ([
                       "CREATE EXTENSION tablefunc SCHEMA sqlverify_t",
                       "CREATE OPERATOR sqlverify_t.@@@ (FUNCTION = sqlverify_t.crosstab, RIGHTARG = text)"] + [
                       _FN % ("f%d() RETURNS int" % i, "PERFORM %s; RETURN 1;" % x) for i, x in enumerate((
                           "('SELECT sqlverify_t.act()'::text).crosstab",
                           "OPERATOR(sqlverify_t.@@@) 'SELECT sqlverify_t.act()'::text"), 3)] if tables else []):
            r = eng.run(st)
            assert r.ok, (st, r.error)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    names = {o["name"] for o in res["objects"]}
    assert "over_lay" in names and not names & {"f1", "f2", "f3", "f4", "act", "substring"}, names


@pytest.mark.parametrize("tampered", [True, False])
def test_a_member_of_an_extension_that_is_not_compiled_is_judged_by_its_text(pg, other, tmp_path, tampered):
    """IMMUTABLE is taken from an extension's compiled code only: a function added to it, or put in place of one of its own,
    that acts is left out, by its name, in an aggregate and in a cast; what citext and uuid-ossp bring stays compared."""
    if len(pg.run("SELECT 1 FROM pg_available_extensions WHERE name IN ('citext', 'uuid-ossp')").rows) < 2:
        pytest.skip("the server has no citext or uuid-ossp")
    act = " LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN PERFORM sqlverify_t.act(); RETURN NULL; END $$"
    for eng in (pg, other):
        for st in ["DROP SCHEMA IF EXISTS sqlverify_u CASCADE", "CREATE SCHEMA sqlverify_u",
                   _FN % ("act() RETURNS int", _ACT), "CREATE EXTENSION citext SCHEMA sqlverify_u",
                   'CREATE EXTENSION "uuid-ossp" SCHEMA sqlverify_u'] + ([
                   "CREATE FUNCTION sqlverify_u.h(int, int) RETURNS int" + act, "ALTER EXTENSION citext ADD FUNCTION sqlverify_u.h(int, int)",
                   "CREATE AGGREGATE sqlverify_u.ag(int) (SFUNC = sqlverify_u.h, STYPE = int)",
                   "ALTER EXTENSION citext ADD AGGREGATE sqlverify_u.ag(int)",
                   "CREATE OR REPLACE FUNCTION sqlverify_u.citext(boolean) RETURNS sqlverify_u.citext" + act.replace("AS", "STRICT AS", 1)] if tampered else []) + [
                       _FN % (n + "() RETURNS int", "PERFORM %s; RETURN 1;" % x) for n, x in (
                           *((("f_name", "sqlverify_u.h(1, 1)"), ("f_agg", "sqlverify_u.ag(1)")) if tampered else ()),
                           ("f_cast" if tampered else "ok_cast", "true::sqlverify_u.citext"),
                           ("ok_citext", "'a'::sqlverify_u.citext OPERATOR(sqlverify_u.=) 'A'::sqlverify_u.citext"),
                           ("ok_uuid", "sqlverify_u.uuid_generate_v4()"), ("ok_replace", "replace('a', 'b', 'c')"))]:
            r = eng.run(st)
            assert r.ok, (st, r.error)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    names = {o["name"] for o in res["objects"]}
    assert names == {"ok_cast", "ok_citext", "ok_uuid", "ok_replace"} if not tampered else \
        "ok_uuid" in names and not names & {"act", "f_name", "f_agg", "f_cast"}, res["left_out"]


def test_a_view_that_calls_an_sql_function_is_planned_under_the_applications_path(pg, other, tmp_path):
    """The server puts the text of such a function into the plan of the view: a table named without its schema is found."""
    try:
        for eng in (pg, other):
            for st in ["CREATE TABLE public.sqlverify_loc (f text)", "INSERT INTO public.sqlverify_loc VALUES ('yyyy')",
                       "CREATE TABLE sqlverify_t.t (d date)", "INSERT INTO sqlverify_t.t VALUES ('2020-01-02')",
                       "CREATE FUNCTION sqlverify_t.fmt(date) RETURNS text LANGUAGE sql STABLE AS "
                       "$$ SELECT to_char($1, COALESCE((SELECT f FROM sqlverify_loc), 'dd')) $$",
                       "CREATE VIEW sqlverify_t.v AS SELECT sqlverify_t.fmt(d) AS y FROM sqlverify_t.t"]:
                r = eng.run(st)
                assert r.ok, (st, r.error)
        code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url)
    finally:
        pg.run("DROP TABLE IF EXISTS public.sqlverify_loc CASCADE")
    view = [o for o in res["objects"] if o["kind"] == "view"]
    assert [o["verdict"].startswith("SAME") for o in view] == [True], view


def test_a_default_of_a_view_is_followed_when_a_routine_writes_through_it(pg, other, tmp_path):
    for eng in (pg, other):
        for st in ["CREATE TABLE sqlverify_t.t (id serial, b text)", _FN % ("act() RETURNS int", "COPY (SELECT 1) TO '/dev/null'; RETURN 1;"),
                   "CREATE VIEW sqlverify_t.v AS SELECT * FROM sqlverify_t.t", "CREATE VIEW sqlverify_t.over_ AS SELECT * FROM sqlverify_t.v",
                   "CREATE VIEW sqlverify_t.plain AS SELECT * FROM sqlverify_t.t",
                   "ALTER VIEW sqlverify_t.v ALTER COLUMN id SET DEFAULT sqlverify_t.act()"] + [
                       _FN % ("w_%s() RETURNS int" % v, "INSERT INTO sqlverify_t.%s (b) VALUES ('q'); RETURN 1;" % v)
                       for v in ("v", "over_", "plain")]:
            r = eng.run(st)
            assert r.ok, (st, r.error)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    names = {o["name"] for o in res["objects"]}
    assert {"w_plain", "v", "over_"} <= names and not names & {"w_v", "w_over_"}, names


@pytest.mark.parametrize("sql", ["btrim(point) RETURNS text", "timezone(text, point) RETURNS int", "lower(name) RETURNS text",
                                 "quote_ident(name) RETURNS text"])
def test_a_function_that_sql_calls_without_its_name_added_to_pg_catalog_ends_the_run(pg, other, tmp_path, capsys, sql):
    """TRIM(x), x AT TIME ZONE 'UTC' and the tool's own lower(nspname) call the function of pg_catalog that fits, also one that
    somebody added: it raises an error here, which would be told."""
    assert other.run("CREATE FUNCTION pg_catalog.%s LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'SVTRAP'; END $$" % sql).ok
    try:
        assert _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url)[0] == 2
        err = capsys.readouterr().err
        assert "function %s(" % sql.split("(")[0] in err and "SVTRAP" not in err, err
    finally:
        other.run("DROP FUNCTION pg_catalog.%s" % sql.split(" RETURNS")[0])


@pytest.mark.parametrize("made,dropped,told", [
    ("FUNCTION pg_catalog.pg_describe_object(a int, b int, c int) RETURNS text %s", "", "function pg_describe_object(integer"),
    ("FUNCTION pg_catalog.lower(a int) RETURNS text %s", "", "function lower(integer)"),
    ("FUNCTION pg_catalog.hashtextextended(a text, b int) RETURNS bigint %s", "", "function hashtextextended(text,integer)"),
    ("FUNCTION pg_catalog.text(a int) RETURNS text %s", "", ""),
    ("FUNCTION public.sv_o(a oid, b int) RETURNS boolean %s", "OPERATOR pg_catalog.< (oid, int)", "operator"),
    ("FUNCTION public.sv_c(a oid) RETURNS text %s", "CAST (oid AS text)", "cast from oid to text"),
    ("FUNCTION public.sv_a(a bigint, b text) RETURNS bigint %s", "AGGREGATE pg_catalog.count(text)", "function count(text)")])
def test_the_question_for_what_was_added_runs_nothing_of_it(pg, other, tmp_path, capsys, made, dropped, told):
    body = "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'SVTRAP'; END $$"
    name = made[len("FUNCTION "):].split(" RETURNS")[0]
    assert other.run("CREATE " + made % body).ok
    try:
        if dropped:
            assert other.run({"OP": "CREATE OPERATOR pg_catalog.< (LEFTARG = oid, RIGHTARG = int, FUNCTION = public.sv_o)",
                              "CA": "CREATE CAST (oid AS text) WITH FUNCTION public.sv_c(oid)",
                              "AG": "CREATE AGGREGATE pg_catalog.count(text) (sfunc = public.sv_a, stype = bigint, initcond = 0)"}[
                                  dropped[:2]]).ok
        code = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url)[0]
        err = capsys.readouterr().err
        assert "SVTRAP" not in err and (code == 2 and told in err if told else "were changed" not in err), err
    finally:
        if dropped:
            other.conn.execute("DROP " + dropped)
        other.conn.execute("DROP FUNCTION " + name)


def test_what_a_run_sends_calls_no_function_that_is_not_on_the_list_and_runs_no_added_cast(pg, other, tmp_path, monkeypatch, caplog):
    """Every text sent in a run with calls, effects, copied rows and a table with partitions: each function of pg_catalog in it is one
    whose name the check at the start looks for; and casts that somebody added over ordinary types and row types (they raise) do not run."""
    import psycopg

    from sqlverify.engines.postgres import OWN_CALLS
    kinds = ("bigint", "timestamptz", "smallint", "integer", "numeric", "real", "double precision", "date", "timestamp", "interval",
             "integer[]", "sqlverify_t.p") + (("xid8",) if pg.major >= 13 else ())
    for eng in (pg, other):
        for st in ["CREATE TABLE sqlverify_t.p (id int PRIMARY KEY, v int) PARTITION BY RANGE (id)",
                   "CREATE TABLE sqlverify_t.p1 PARTITION OF sqlverify_t.p FOR VALUES FROM (0) TO (100)",
                   "INSERT INTO sqlverify_t.p SELECT i, i FROM generate_series(1, 5) i", "CREATE TABLE sqlverify_t.t (id serial PRIMARY KEY, a int)",
                   "INSERT INTO sqlverify_t.t (a) VALUES (1), (2)", "CREATE VIEW sqlverify_t.vw AS SELECT id, a FROM sqlverify_t.t",
                   _FN % ("wp(k int) RETURNS int", "UPDATE sqlverify_t.p SET v = 7 WHERE id = k; RETURN k;"),
                   _FN % ("w(k int) RETURNS int", "INSERT INTO sqlverify_t.t (a) VALUES (k); RETURN k;"),
                   _FN % ("trg() RETURNS trigger", "NEW.a := 1; RETURN NEW;"),
                   "CREATE TRIGGER tr BEFORE UPDATE ON sqlverify_t.t FOR EACH ROW EXECUTE FUNCTION sqlverify_t.trg()"]:
            r = eng.run(st)
            assert r.ok, (st, r.error)
    sent: list = []
    for cls in (psycopg.Cursor, psycopg.ServerCursor):
        def execute(self, query, *a, _of=cls.execute, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
            sent.append(query if isinstance(query, str) else str(query))
            return _of(self, query, *a, **k)
        monkeypatch.setattr(cls, "execute", execute)
    url = URL.split("?")[0] + "?schema=sqlverify_t"
    try:
        del sent[:]
        res = _cli(tmp_path, url, other.url, "--compare-effects", "--copy-rows")[1]
        assert {"wp", "w", "vw"} <= {o["name"] for o in res["objects"]}, res["left_out"]
        texts = list(sent)
        for i, k in enumerate(kinds):
            assert other.run("CREATE FUNCTION public.sv_k%d(x %s) RETURNS text LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'SVTRAP'; END $$" %
                             (i, k)).ok, k
            assert other.run("CREATE CAST (%s AS text) WITH FUNCTION public.sv_k%d(%s)" % (k, i, k)).ok, k
        res = _cli(tmp_path, url, other.url, "--compare-effects")[1]  # the objects are left out; the questions before that are asked
        assert res["left_out"] and "SVTRAP" not in json.dumps(res) + caplog.text
    finally:
        for i, k in enumerate(kinds):
            other.run("DROP FUNCTION IF EXISTS public.sv_k%d(%s) CASCADE" % (i, k))
    names = {r[0] for r in pg.conn.execute("SELECT proname FROM pg_catalog.pg_proc WHERE pronamespace = 11").fetchall()}
    called = {m.lower() for t in texts for m in re.findall(r"(?i)(?<![\w.$])(?:pg_catalog\s*\.\s*)?(\w+)\s*\(", re.sub(r"'(?:[^']|'')*'", "''", t))}
    assert len(called & names) > 20 and called & names <= set(OWN_CALLS), (called & names) - set(OWN_CALLS)


@pytest.mark.parametrize("path_set", [True, False])
def test_a_path_that_a_routine_leaves_changed_does_not_reach_the_tools_own_questions(pg, other, tmp_path, capsys, monkeypatch, path_set):
    """A question behind the call that joins two texts: with the tool's own setting of the path taken out, it runs the
    application's operator, which acts: it raises an error."""
    asked = PostgresEngine.effects_txid
    monkeypatch.setattr(PostgresEngine, "effects_txid", lambda self: "%s%s" % (
        asked(self), self.conn.execute("SELECT 'a'::text || 'b'::text").fetchone()[0]))
    for eng in (pg, other):
        for st in [_FN % ("cat_(text, text) RETURNS text", "RAISE EXCEPTION 'SVTRAP';"),
                   "CREATE OPERATOR sqlverify_t.|| (LEFTARG = text, RIGHTARG = text, FUNCTION = sqlverify_t.cat_)",
                   _FN % ("leaves(OUT a int, OUT b int)", "a := 1; b := 2; PERFORM pg_catalog.set_config('search_path', "
                                                         "'sqlverify_t, pg_catalog', true);")]:
            assert eng.run(st).ok, st
    if not path_set:
        monkeypatch.setattr(PostgresEngine, "_path_sql", lambda self, app: "SELECT 1")
    said = ""
    try:
        _, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--only", "leaves")
        said = json.dumps(res)
    except Exception as e:  # raised by the tool's own question
        said = str(e)
    assert ("SVTRAP" in said + capsys.readouterr().err) is not path_set, said[:3000]
    assert not path_set or [o["name"] for o in res["objects"]] == ["leaves"], res["left_out"]


def _made_on(engines: tuple, *statements: str) -> None:
    for eng in engines:
        for st in statements:
            r = eng.run(st)
            assert r.ok, (st, r.error)


@pytest.mark.parametrize("acts", [True, False])
@pytest.mark.parametrize("way", ["", "own", "caller", "called before", "variable", "name"])
def test_an_operator_of_an_extension_is_followed_where_a_path_leads_to_it(pg, other, tmp_path, way, acts):
    """A schema that no path names hides its operators (orafce brings + and - in the schema oracle): what writes + is
    called. Where a path may lead there, or the text names the schema, the code of the extension is read."""
    if not pg.run("SELECT 1 FROM pg_available_extensions WHERE name = 'tablefunc'").rows:
        pytest.skip("the server has no tablefunc")
    to, plus = "SET search_path = sqlverify_t, sqlverify_u", "RETURN 'a'::text + 1;"
    run = "PERFORM sqlverify_t.act(); RETURN $1;" if acts else "RETURN $1 || $2;"
    more = {"": [], "own": [_FN.replace("LANGUAGE", to + " LANGUAGE") % ("f() RETURNS text", plus)],
            "caller": [_FN % ("g() RETURNS text", plus), _FN.replace("LANGUAGE", to + " LANGUAGE") % (
                "f() RETURNS text", "RETURN sqlverify_t.g();")],
            "called before": [_FN % ("p() RETURNS void", "SET LOCAL search_path = sqlverify_t, sqlverify_u;"),
                              _FN % ("f() RETURNS text", "PERFORM sqlverify_t.p(); " + plus)],
            "variable": [_FN % ("f() RETURNS text", "PERFORM set_config('search_path', concat('sqlverify_', 'u'), true); " + plus)],
            "name": [_FN % ("f() RETURNS text", "RETURN 'a'::text OPERATOR(sqlverify_u.+) 1;")]}[way]
    _made_on((pg, other), "DROP SCHEMA IF EXISTS sqlverify_u CASCADE", "CREATE SCHEMA sqlverify_u", _FN % ("act() RETURNS int", _ACT),
             "CREATE EXTENSION tablefunc SCHEMA sqlverify_u",
             "CREATE FUNCTION sqlverify_u.plus(text, int) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN %s END $$" % run,
             "CREATE OPERATOR sqlverify_u.+ (LEFTARG = text, RIGHTARG = int, FUNCTION = sqlverify_u.plus)",
             "ALTER EXTENSION tablefunc ADD FUNCTION sqlverify_u.plus(text, int)", "ALTER EXTENSION tablefunc ADD OPERATOR sqlverify_u.+ (text, int)",
             _FN % ("ok(p int) RETURNS int", "RETURN p + 1;"), *more)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    names = {o["name"] for o in res["objects"]}
    assert ("f" in names) is (bool(way) and not acts), (names, res["left_out"])
    assert ("ok" in names) is (not acts or way in ("", "name")), (names, res["left_out"])


def test_a_number_that_an_object_of_an_extension_has_too_hides_nothing(pg, other, tmp_path):
    """The number of an object is unique in its own catalog only. After pg_upgrade a type of an extension can have the number of
    a function of the application: that function was neither read nor compared, and what calls it ran."""
    far = "CREATE FUNCTION sqlverify_t.%s LANGUAGE plpgsql AS $$ BEGIN PERFORM sqlverify_t.act(); RETURN %s; END $$"
    twice = """INSERT INTO pg_catalog.pg_depend SELECT c::regclass, x.o, 0, 'pg_extension'::regclass, e.oid, 0, 'e' FROM pg_extension e, (
        SELECT 'pg_type' AS c, oid AS o FROM pg_proc WHERE pronamespace = 'sqlverify_t'::regnamespace UNION ALL
        SELECT 'pg_proc', oid FROM pg_class WHERE relnamespace = 'sqlverify_t'::regnamespace UNION ALL
        SELECT 'pg_proc', oid FROM pg_type WHERE typnamespace = 'sqlverify_t'::regnamespace UNION ALL
        SELECT 'pg_proc', oid FROM pg_operator WHERE oprnamespace = 'sqlverify_t'::regnamespace UNION ALL
        SELECT 'pg_class', oid FROM pg_cast WHERE oid >= 16384 UNION ALL SELECT 'pg_proc', t.oid FROM pg_trigger t JOIN pg_class k
        ON k.oid = t.tgrelid WHERE k.relnamespace = 'sqlverify_t'::regnamespace) x WHERE e.extname = 'plpgsql'"""
    for eng, plus in ((pg, 0), (other, 1)):
        _made_on((eng,), _FN % ("act() RETURNS int", _ACT), far % ("h(x text) RETURNS text", "x"),
                 _FN % ("f_call() RETURNS text", "RETURN sqlverify_t.h('a');"), "CREATE TABLE sqlverify_t.t (id int PRIMARY KEY, a int)",
                 "INSERT INTO sqlverify_t.t VALUES (1, 1), (2, 2)", "CREATE VIEW sqlverify_t.v AS SELECT id, sqlverify_t.h('a') AS x FROM sqlverify_t.t",
                 "CREATE VIEW sqlverify_t.v_ok AS SELECT id, a FROM sqlverify_t.t", "CREATE TYPE sqlverify_t.mood AS ENUM ('a', 'b')",
                 far % ("c(m sqlverify_t.mood) RETURNS text", "'x'"), "CREATE CAST (sqlverify_t.mood AS text) WITH FUNCTION sqlverify_t.c AS IMPLICIT",
                 _FN % ("f_cast() RETURNS text", "RETURN upper('a'::sqlverify_t.mood);"), far % ("o(a text, b int) RETURNS text", "a"),
                 "CREATE OPERATOR sqlverify_t.+ (LEFTARG = text, RIGHTARG = int, FUNCTION = sqlverify_t.o)",
                 _FN % ("f_op() RETURNS text", "RETURN 'a'::text + 1;"), "CREATE TABLE sqlverify_t.w (id int PRIMARY KEY)",
                 far % ("tg() RETURNS trigger", "NEW"), "CREATE TRIGGER tr BEFORE INSERT ON sqlverify_t.w FOR EACH ROW EXECUTE FUNCTION sqlverify_t.tg()",
                 _FN % ("f_write(k int) RETURNS int", "INSERT INTO sqlverify_t.w VALUES (k); RETURN k;"),
                 _FN % ("port(x int) RETURNS int", "RETURN x * 2 - %d;" % plus), _FN % ("ok(x int) RETURNS int", "RETURN x * 2;"), twice)
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    got = {o["name"]: o["verdict"] for o in res["objects"]}
    assert {"port", "ok", "v_ok"} <= set(got) and not set(got) & {"h", "f_call", "v", "f_cast", "f_op", "f_write", "act"}, (got, res["left_out"])
    assert code == 1 and "DIFFERENT" in got["port"] and "NO DIFFERENCE" in got["ok"], got


def test_the_uses_of_orafce_that_a_port_from_oracle_has_are_called(pg, tmp_path):
    """The rules for a target, on the catalog as the server gives it: what computes is called, also where the schema oracle is
    in a path; what keeps a state of the session or acts (declared VOLATILE) is not."""
    if not pg.run("SELECT 1 FROM pg_available_extensions WHERE name = 'orafce'").rows:
        pytest.skip("the server has no orafce")
    from sqlverify.engines import connect
    from sqlverify.pg_builtins import harmless_code, unit_reasons
    uses = {"p timestamptz": ["oracle.add_months(p, 1)", "oracle.trunc(p)"], "p numeric": ["oracle.round(p, 1)"], "p timestamp": ["p + interval '1 day'"],
            "p date": ["oracle.add_months(p, 1)", "oracle.last_day(p)", "oracle.trunc(p, 'month')", "oracle.months_between(p, p)",
                       "oracle.next_day(p, 1)", "oracle.round(p, 'month')", "p + 1", "p - 1"],
            "p int": ["oracle.nvl(p, 0)", "oracle.nvl2(p, 1, 0)", "oracle.decode(p, 1, 'a'::text, 'b'::text)", "oracle.to_char(p)",
                      "oracle.greatest(p, 1)", "oracle.mod(p, 2)", "oracle.numtodsinterval(p, 'day')", "p + 1", "oracle.sysdate()"],
            "p text": ["oracle.instr(p, 'a')", "oracle.substr(p, 1, 2)", "oracle.to_date(p, 'YYYY-MM-DD')", "oracle.lpad(p, 5)",
                       "oracle.to_number(p)", "oracle.regexp_replace(p, 'a', 'b')", "oracle.regexp_like(p, 'a')", "plvstr.rvrs(p)",
                       "dbms_assert.enquote_literal(p)", "(SELECT oracle.listagg(x) FROM (VALUES (p)) v(x))"]}
    acts = ["dbms_output.put_line('a')", "dbms_random.value()", "utl_file.fremove('a', 'b')"]
    made = ["CREATE FUNCTION sqlverify_t.%s(%s) RETURNS text LANGUAGE sql AS $$ SELECT (%s)::text $$" % x for x in [
        ("ok%d" % i, a, u) for i, (a, u) in enumerate([(a, u) for a, us in uses.items() for u in us])] + [
        ("act%d" % i, "", u) for i, u in enumerate(acts)]]
    in_path = "CREATE FUNCTION sqlverify_t.ok_path(p timestamp) RETURNS text LANGUAGE sql SET search_path = oracle, sqlverify_t, pg_catalog AS " \
        "$$ SELECT (p::oracle.date + 1)::text || substr('abc', 2) || round(1.5) $$"
    try:
        _made_on((pg,), "CREATE EXTENSION orafce", "SET check_function_bodies = off", *made)
        for more in ((), (in_path,)):
            _made_on((pg,), *more)
            eng = connect(parse(URL.split("?")[0] + "?schema=sqlverify_t", ""))
            try:
                cat = eng.catalog(["sqlverify_t"])
                got = unit_reasons(cat, target=True)
            finally:
                eng.close()
            assert {n for n, why in got.items() if why} == {"act%d" % i for i in range(len(acts))}, {n: w for n, w in got.items() if w}
            assert len(harmless_code(cat)) >= 50 and ("oracle" in cat.path_schemas) is bool(more)
    finally:
        pg.run("DROP EXTENSION IF EXISTS orafce CASCADE")


@pytest.mark.parametrize("effects", [True, False])
def test_the_default_of_a_parameter_of_an_extensions_function_is_read(pg, other, tmp_path, effects):
    """It runs with the call that leaves the argument out and stands in no text of the function; a compiled one has no text."""
    if not pg.run("SELECT 1 FROM pg_available_extensions WHERE name = 'tablefunc'").rows:
        pytest.skip("the server has no tablefunc")
    made = lambda name, second, how: [  # noqa: E731
        "CREATE FUNCTION sqlverify_u.%s(x text, z %s) RETURNS int %s" % (name, second, how),
        "ALTER EXTENSION tablefunc ADD FUNCTION sqlverify_u.%s(text, %s)" % (name, second.split()[0])]
    calls = lambda n, call: (_FN % ("%s(k int) RETURNS int" % n, "RETURN %s;" % call)).replace(  # noqa: E731
        "LANGUAGE", "SET search_path = sqlverify_t, sqlverify_u LANGUAGE")
    text, compiled = "LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN 1; END $$", "LANGUAGE internal IMMUTABLE AS 'hashtext'"
    _made_on((pg, other), "DROP SCHEMA IF EXISTS sqlverify_u CASCADE", "CREATE SCHEMA sqlverify_u", "CREATE EXTENSION tablefunc SCHEMA sqlverify_u",
             _FN % ("act() RETURNS int", _ACT), *made("sinh", "int DEFAULT sqlverify_t.act()", text), calls("f_text", "sinh('a'::text)"),
             *made("cosh", "int DEFAULT sqlverify_t.act()", compiled), calls("f_compiled", "cosh('a'::text)"),
             *made("second", "int DEFAULT sqlverify_t.act()", compiled), *made("exp", "int DEFAULT sqlverify_u.second('a')", text),
             calls("f_chain", "exp('a'::text)"), *made("vol", "int DEFAULT 5", "LANGUAGE internal VOLATILE AS 'hashtext'"),
             calls("f_volatile", "sqlverify_u.vol('a'::text)"), *made("sign", "int DEFAULT 1", text), calls("ok_text", "sign('a'::text)"),
             *made("sqrt", "int DEFAULT 5", compiled),
             calls("ok_compiled", "sqrt('a'::text)"), *made("mod", "text DEFAULT lower('A')", text), calls("ok_call", "mod('a'::text)"))
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, *["--compare-effects"][:effects])
    names = {o["name"] for o in res["objects"]}
    assert {"ok_text", "ok_compiled", "ok_call"} <= names and not names & {"f_text", "f_compiled", "f_chain", "f_volatile", "act"}, (names, res["left_out"])


@pytest.mark.parametrize("acts", [True, False])
@pytest.mark.parametrize("way", ["routine", "view", "default", "check"])
def test_a_path_that_is_set_before_leads_to_the_code_of_an_extension(pg, other, tmp_path, way, acts):
    """The application has h(int), an extension h(text) and an operator in a schema that only a path set elsewhere names."""
    if not pg.run("SELECT 1 FROM pg_available_extensions WHERE name = 'tablefunc'").rows:
        pytest.skip("the server has no tablefunc")
    sets, body = "set_config('search_path', 'sqlverify_t, sqlverify_u', true)", "PERFORM sqlverify_t.act(); RETURN 1;" if acts else "RETURN 1;"
    before = {"routine": [_FN % ("p() RETURNS void", "SET LOCAL search_path = sqlverify_t, sqlverify_u;")],
              "view": ["CREATE VIEW sqlverify_t.v AS SELECT %s AS s" % sets],
              "default": [_FN % ("p(s text DEFAULT %s) RETURNS void" % sets, "NULL;")],
              "check": ["CREATE TABLE sqlverify_t.w (id int PRIMARY KEY, CHECK (%s IS NOT NULL))" % sets]}[way]
    first = {"view": "PERFORM s FROM sqlverify_t.v; ", "check": "INSERT INTO sqlverify_t.w VALUES (k + 100); "}.get(way, "PERFORM sqlverify_t.p(); ")
    _made_on((pg, other), "DROP SCHEMA IF EXISTS sqlverify_u CASCADE", "CREATE SCHEMA sqlverify_u", "CREATE EXTENSION tablefunc SCHEMA sqlverify_u",
             _FN % ("act() RETURNS int", _ACT), _FN % ("h(k int) RETURNS int", "RETURN k;"),
             "CREATE FUNCTION sqlverify_u.h(text) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN %s END $$" % body,
             "CREATE FUNCTION sqlverify_u.plus(text, int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN %s END $$" % body,
             "CREATE OPERATOR sqlverify_u.+ (LEFTARG = text, RIGHTARG = int, FUNCTION = sqlverify_u.plus)",
             "ALTER EXTENSION tablefunc ADD FUNCTION sqlverify_u.h(text)", "ALTER EXTENSION tablefunc ADD FUNCTION sqlverify_u.plus(text, int)",
             "ALTER EXTENSION tablefunc ADD OPERATOR sqlverify_u.+ (text, int)", *before,
             _FN % ("g_h() RETURNS int", "RETURN h('a'::text);"), _FN % ("g_o() RETURNS int", "RETURN 'a'::text + 1;"),
             _FN % ("f_h(k int) RETURNS int", first + "RETURN sqlverify_t.g_h();"), _FN % ("f_o(k int) RETURNS int", first + "RETURN sqlverify_t.g_o();"),
             _FN % ("ok(k int) RETURNS int", "RETURN k * 2;"))
    code, res = _cli(tmp_path, URL.split("?")[0] + "?schema=sqlverify_t", other.url, "--compare-effects")
    names = {o["name"] for o in res["objects"]}
    assert "ok" in names and names & {"f_h", "f_o"} == (set() if acts else {"f_h", "f_o"}), (names, res["left_out"])
