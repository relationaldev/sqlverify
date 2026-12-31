"""The phase 1 fix round, live, on a small application of its own (tests/fixtures/oracle_fixes.sql and its port
tests/fixtures/postgres_fixes.sql, every object named fx_...). Skipped unless both servers are named, as in
tests/test_packages_live.py: SQLVERIFY_TEST_ORA (a schema used for nothing else; the test drops and creates its fx_
objects there, and drops them at the end) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with
SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases). The BOOLEAN checks need Oracle 23ai or later.

Checked: a function that reaches Oracle-supplied code not known to change no data is left out and never called (the
table it would write is unchanged); BOOLEAN is passed and compared; an argument that does not fit a bigint parameter
is not passed and the narrowing is reported; the session time zone is set on both sides and recorded; the routines of
a package whose specification does not compile are listed; values built around the literals of a function's text
and days of the data at midnight find the differences planted for them."""
from __future__ import annotations

import json
import os
import re

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DATABASE = pg_database("sqlverify_fixes")
ORA_OBJECTS = [("PACKAGE", n) for n in ("fx_xml", "fx_bool", "fx_num", "fx_time", "fx_badspec", "fx_text",
                                        "fx_day")] + \
    [("FUNCTION", "fx_store_rows"), ("FUNCTION", "fx_negate"), ("TABLE", "fx_items"), ("TABLE", "fx_events")]


def _oracle(statements: list[str] | None = None) -> list:
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    out = []
    for st in statements or []:
        cur.execute(st)
        out.append(cur.fetchall() if cur.description else None)
    con.close()
    return out


def _drop_oracle() -> None:
    import oracledb
    ep = parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD")
    con = oracledb.connect(user=ep.user, password=ep.password, dsn="%s:%d/%s" % (ep.host, ep.port, ep.database))
    cur = con.cursor()
    for typ, name in ORA_OBJECTS:
        try:
            cur.execute("DROP %s %s%s" % (typ, name, " PURGE" if typ == "TABLE" else ""))
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


@pytest.fixture(scope="module")
def estate() -> str:
    """The Oracle objects and the PostgreSQL port; returns the target URL. Removed at the end."""
    from sqlverify.engines import connect
    _drop_oracle()
    text = open(os.path.join(FIX, "oracle_fixes.sql"), encoding="utf-8").read()
    _oracle([st for st in ("\n".join(l for l in s.splitlines() if not l.startswith("-- ")).strip()
                           for s in re.split(r"(?m)^/\s*$", text)) if st])
    (bad,) = _oracle(["SELECT object_name, object_type FROM user_objects WHERE status <> 'VALID' AND object_name "
                      "LIKE 'FX\\_%' ESCAPE '\\'"])
    assert bad == [("FX_BADSPEC", "PACKAGE")], bad
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    assert eng.run("CREATE DATABASE %s" % DATABASE).ok
    eng.close()
    base = PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE
    eng = connect(parse(base, "SQLVERIFY_TEST_PG_PASSWORD"))
    r = eng.run(open(os.path.join(FIX, "postgres_fixes.sql"), encoding="utf-8").read())
    eng.close()
    assert r.ok, r.error
    yield base + "?schema=app"
    _drop_oracle()
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    eng.close()


def _run(tmp_path: os.PathLike, target: str, name: str, *extra: str) -> tuple[int, dict, str]:
    out = os.path.join(str(tmp_path), name)
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--objects", "functions",
                     "--only", "^fx_", "--out", out] + list(extra))
    md = open(os.path.join(out, "report.md"), encoding="utf-8").read()
    return code, json.load(open(os.path.join(out, "report.json"), encoding="utf-8")), md


@pytest.fixture(scope="module")
def run_utc(estate: str, tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, str]:
    (before,) = _oracle(["SELECT COUNT(*) FROM fx_items"])
    code, res, md = _run(tmp_path_factory.mktemp("utc"), estate, "out")
    (after,) = _oracle(["SELECT COUNT(*) FROM fx_items"])
    assert code == 1 and before == after == [(1,)]
    assert res["tables_after_calls"]["changed"] == []
    return res, md


def _routines(res: dict) -> dict:
    return {r["name"]: r for r in res["packages"]["routines"]}


def _objects(res: dict) -> dict:
    return {o["name"]: o for o in res["objects"]}


def test_d1_a_function_reaching_unlisted_oracle_code_is_left_out_and_never_called(run_utc: tuple) -> None:
    res, md = run_utc
    rt = _routines(res)
    why = rt["fx_xml.load_rows"]["left_out"]
    assert why.startswith("whether it changes data is unknown") and "DBMS_XMLSTORE" in why, why
    assert "DBMS_LOB.WRITEAPPEND" in rt["fx_xml.appended"]["left_out"]
    assert rt["fx_xml.hashed"].get("verdict") and not rt["fx_xml.hashed"].get("left_out")  # UTL_RAW, DBMS_LOB.GETLENGTH
    # and the constant DBMS_LOB.LOBMAXSIZE are on the list: compared
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    assert "DBMS_XMLSTORE" in left["fx_store_rows"]  # a standalone function: the same rule
    assert not [o for o in res["objects"] if o["name"] in ("fx_xml.load_rows", "fx_store_rows")]


def test_d2_boolean_is_passed_and_compared(run_utc: tuple) -> None:
    res, _ = run_utc
    objs = _objects(res)
    assert objs["fx_bool.pick"]["verdict"] == "DIFFERENT"
    differing = objs["fx_bool.pick"]["evidence"]["differing_calls"]
    assert any(c["values"][0] is None for c in differing)  # a NULL flag: ELSE on Oracle, the first on the port
    assert objs["fx_bool.is_long"]["verdict"] == "DIFFERENT"  # '' is NULL on Oracle
    assert objs["fx_negate"]["verdict"] == "NO DIFFERENCE IN n CALLS"
    assert {tuple(c["values"]) for c in objs["fx_negate"]["calls"]} >= {(True,), (False,), (None,)}


def test_d3_an_argument_that_does_not_fit_bigint_is_not_passed_and_the_narrowing_is_told(run_utc: tuple) -> None:
    res, md = run_utc
    o = _objects(res)["fx_num.twice"]
    # the edges of the target's bigint (passed since the polish round) overflow p_n * 2 on the target only: the one
    # difference this function has; every other call agrees
    assert o["verdict"] == "ERROR ON ONE SIDE", o["reason"]
    edges = ({"dec": "9223372036854775807"}, {"dec": "-9223372036854775808"})
    assert {json.dumps(c["values"][0]) for c in o["calls"] if c["outcome"] == "error_target"} == \
        {json.dumps(v) for v in edges}
    assert o["outcomes"].get("not_fit", 0) > 0
    assert not [c for c in o["calls"] if c["outcome"] != "not_fit" and "." in json.dumps(c["values"])]
    (n,) = o["narrowed"]
    assert n["parameter"] == "p_n" and n["side"] == "target" and "a fraction" in n["cannot_pass"][0]
    assert [x["function"] for x in res["narrowed_parameters"]] == ["fx_num.twice"]
    assert "## Arguments that do not fit a parameter" in md and "| fx_num.twice | p_n | NUMBER | bigint |" in md


def test_d4_the_session_time_zone_is_set_on_both_sides_and_recorded(run_utc: tuple, estate: str,
                                                                    tmp_path: os.PathLike) -> None:
    res, md = run_utc
    assert res["settings"]["time_zone"] == "UTC"
    assert res["source"]["session"]["session_time_zone"] in ("UTC", "+00:00")
    assert res["target"]["session"]["session_time_zone"] == "UTC"
    assert "| session time zone | UTC (set on both sides)" in md
    code, res2, md2 = _run(tmp_path, estate, "tz", "--time-zone=-05:00", "--only", "^fx_time")
    assert res2["source"]["session"]["session_time_zone"] == "-05:00"
    assert res2["target"]["session"]["session_time_zone"] in ("<-05>+05", "-05:00")
    o = _objects(res2)["fx_time.epoch_of"]
    epoch = [c for c in o["calls"] if c["values"] == ["TS:1970-01-01 00:00:00"]]
    assert epoch and epoch[0]["source"] == {"dec": "18000"} and epoch[0]["target"] == {"dec": "18000"}
    # the two agree on every date after the change of calendar in 1582 (the days before it are counted otherwise)
    assert all(c["values"][0] < "TS:1583" for c in o["calls"] if c["outcome"] == "differs")
    first = [c for c in _objects(res)["fx_time.epoch_of"]["calls"] if c["values"] == ["TS:1970-01-01 00:00:00"]]
    assert first[0]["source"] == first[0]["target"] == {"dec": "0"}  # at UTC
    assert "| session time zone | -05:00 (set on both sides)" in md2


def test_d5_d6_a_package_whose_specification_does_not_compile_is_accounted_for(run_utc: tuple) -> None:
    res, md = run_utc
    rt = _routines(res)
    for name in ("fx_badspec.ok_first", "fx_badspec.wrong", "fx_badspec.ok_last"):
        assert rt[name]["left_out"].startswith("not valid on the source (the package specification does not "
                                               "compile there)"), rt.get(name)
    nm = res["packages"]["naming"]["FX_BADSPEC"]
    assert "in the specification is followed by IS" in nm["specification_problem"]
    assert "has no BEGIN" not in json.dumps(res["packages"])


def test_d7_values_built_around_the_literals_of_the_text_find_the_differences(run_utc: tuple) -> None:
    res, _ = run_utc
    objs = _objects(res)
    dom = objs["fx_text.domain_of"]
    assert dom["verdict"] == "DIFFERENT", dom["reason"]
    assert {c["values"][0] for c in dom["evidence"]["differing_calls"]} & {"a@", "a@b@c", "@"}
    inner = objs["fx_text.inner_of"]
    assert inner["verdict"] == "DIFFERENT", inner["reason"]
    assert ["b", "<b>no</b>"] in [c["values"][::-1] for c in inner["evidence"]["differing_calls"]]
    assert all(c["origin"] == "derived" for c in inner["evidence"]["differing_calls"])


def test_d8_days_of_the_data_are_also_passed_at_midnight(run_utc: tuple) -> None:
    res, _ = run_utc
    o = _objects(res)["fx_day.count_day"]
    assert o["verdict"] == "DIFFERENT", o["reason"]
    calls = {c["values"][0]: c for c in o["calls"]}
    assert calls["TS:2021-03-04 00:00:00"]["source"] == {"dec": "1"}
    assert calls["TS:2021-03-04 00:00:00"]["target"] == {"dec": "0"}
    assert calls["TS:2021-03-04 10:15:00"]["outcome"] == "same"


# ---------------------------------------------------------------- 0.4.1: what an account cannot see, and what it sees.
# The second part needs an account that reads APP's tables and may execute its functions, and nothing more:
# SQLVERIFY_TEST_ORA_READER (for example oracle://READER@127.0.0.1:1521/FREEPDB1), the password in
# SQLVERIFY_TEST_ORA_READER_PASSWORD. The test grants it what it needs on the objects it creates.

READER = os.environ.get("SQLVERIFY_TEST_ORA_READER")
HC_LOG = "PROCEDURE hc_log(p VARCHAR2) IS PRAGMA AUTONOMOUS_TRANSACTION; BEGIN INSERT INTO hc_l VALUES (p); COMMIT; END;"
HC_TEXTS = [
    "TABLE hc_t (id NUMBER(9) PRIMARY KEY, amt NUMBER(10,2))", "TABLE hc_l (who VARCHAR2(40))", HC_LOG,
    "FUNCTION hc_w(p VARCHAR2) RETURN NUMBER IS BEGIN hc_log(p); RETURN 0; END;",
    "FUNCTION hc_d(p NUMBER) RETURN NUMBER DETERMINISTIC IS BEGIN hc_log('column'); RETURN p; END;",
    "TABLE hc_tv (id NUMBER(9) PRIMARY KEY, v NUMBER GENERATED ALWAYS AS (hc_d(id)) VIRTUAL)",
    "VIEW hc_v AS SELECT id, amt + hc_w('view') amt FROM hc_t", "VIEW hc_vok AS SELECT id, amt FROM hc_t",
    "SYNONYM hc_syn FOR hc_log",
    "PACKAGE hc_init AS c CONSTANT NUMBER := 0; v NUMBER := 0; END;",
    "PACKAGE BODY hc_init AS BEGIN hc_log('init'); END;",
    "PACKAGE hc_spec AS v NUMBER := hc_w('spec'); END;",
    "TYPE hc_ty AS OBJECT (x NUMBER, MEMBER FUNCTION g RETURN NUMBER, STATIC FUNCTION s RETURN NUMBER)",
    "TYPE BODY hc_ty AS MEMBER FUNCTION g RETURN NUMBER IS BEGIN hc_log('type'); RETURN x; END; STATIC FUNCTION s "
    "RETURN NUMBER IS BEGIN hc_log('static'); RETURN 0; END; END;",
    "VIEW hc_vs AS SELECT id, amt + hc_ty.s() amt FROM hc_t",
    "TYPE hc_tab AS TABLE OF NUMBER", "SEQUENCE hc_s NOCACHE",
    "TYPE hc_tc AS OBJECT (x NUMBER, MEMBER FUNCTION g RETURN NUMBER)",
    "TYPE BODY hc_tc AS MEMBER FUNCTION g RETURN NUMBER IS n NUMBER := x; BEGIN RETURN n; END; END;",
    "TABLE hc_ti (id NUMBER)", "INDEX hc_ix ON hc_ti (hc_d(id))",
    # names outside ASCII, in quotes, and like a word of another engine's grammar
    HC_LOG.replace("hc_log", "hc_prüf", 1), HC_LOG.replace("hc_log", '"Hc Log"', 1),
    HC_LOG.replace("hc_log", "normalize", 1),
    "PACKAGE hc_ü AS FUNCTION w(p NUMBER) RETURN NUMBER; END;",
    "PACKAGE BODY hc_ü AS FUNCTION w(p NUMBER) RETURN NUMBER IS BEGIN hc_log('package ü'); RETURN p; END; END;",
    "FUNCTION hc_größe(p NUMBER) RETURN NUMBER IS BEGIN RETURN p; END;",
    "VIEW hc_vu AS SELECT id, amt + hc_ü.w(1) amt FROM hc_t", "VIEW hc_vg AS SELECT id, hc_größe(amt) amt FROM hc_t"]
HC_FUNCTIONS = {
    "hc_helper": "BEGIN hc_log('helper'); RETURN p; END;", "hc_synonym": "BEGIN hc_syn('synonym'); RETURN p; END;",
    "hc_package": "BEGIN RETURN p + hc_init.v; END;", "hc_initialiser": "BEGIN RETURN p + hc_spec.v; END;",
    "hc_type": "v hc_ty := hc_ty(p); BEGIN RETURN v.g(); END;",
    "hc_calmtype": "v hc_tc := hc_tc(p); BEGIN RETURN v.g(); END;",
    "hc_index": "BEGIN INSERT INTO hc_ti VALUES (p); RETURN p; END;",
    "hc_view": "r NUMBER; BEGIN SELECT MAX(amt) INTO r FROM hc_v; RETURN p; END;",
    "hc_cursor": "c SYS_REFCURSOR; r NUMBER; BEGIN OPEN c FOR 'select hc_w(''cursor'') from dual'; FETCH c INTO r; "
                 "CLOSE c; RETURN p; END;",
    "hc_toggle": "BEGIN --/*\n hc_log('toggle'); --*/\n RETURN p; END;",
    "hc_umlaut": "BEGIN hc_prüf('umlaut'); RETURN p; END;", "hc_quoted": "BEGIN \"Hc Log\"('quoted'); RETURN p; END;",
    "hc_word": "BEGIN normalize('word'); RETURN p; END;", "hc_upackage": "BEGIN RETURN hc_ü.w(p); END;",
    "hc_nextval": "r NUMBER; BEGIN r := hc_s.\"NEXTVAL\"; RETURN p; END;",
    "hc_dburi": "c CLOB; BEGIN c := DBURITYPE('/' || USER || '/HC_V').getclob(); RETURN p; END;",
    "hc_letters": "BEGIN RETURN HC_GRÖßE(p); END;",
    "hc_plain": "BEGIN RETURN p; END;",
    "hc_reads": "c SYS_REFCURSOR; r NUMBER; t hc_tab := hc_tab(1); BEGIN SELECT MAX(amt) INTO r FROM hc_t; OPEN c FOR "
                "SELECT amt FROM hc_vok; CLOSE c; RETURN p; END;"}
HC_CALLED = {"hc_plain", "hc_reads"}


def _hc_drop() -> None:
    import oracledb
    for typ, name in [("FUNCTION", n) for n in HC_FUNCTIONS] + [
            ("VIEW", "hc_vs"), ("VIEW", "hc_vu"), ("VIEW", "hc_vg"), ("PACKAGE", "hc_ü"), ("PROCEDURE", "hc_prüf"), ("PROCEDURE", '"Hc Log"'),
            ("PROCEDURE", "normalize"), ("FUNCTION", "hc_größe"), ("SEQUENCE", "hc_s"),
            ("VIEW", "hc_v"), ("VIEW", "hc_vok"), ("PACKAGE", "hc_init"), ("PACKAGE", "hc_spec"), ("TYPE", "hc_ty"),
            ("TYPE", "hc_tab"), ("SYNONYM", "hc_syn"), ("FUNCTION", "hc_w"), ("PROCEDURE", "hc_log"),
            ("TYPE", "hc_tc"), ("TABLE", "hc_ti"), ("TABLE", "hc_tv"), ("FUNCTION", "hc_d"), ("TABLE", "hc_t"), ("TABLE", "hc_l")]:
        try:
            _oracle(["DROP %s %s%s" % (typ, name, " PURGE" if typ == "TABLE" else "")])
        except oracledb.DatabaseError:
            pass  # not there


@pytest.fixture(scope="module")
def hidden(estate: str) -> str:
    """The hc_ objects on both sides (the port's functions return p); returns the target URL."""
    from sqlverify.engines import connect
    _hc_drop()
    _oracle(["CREATE " + t for t in HC_TEXTS] +
            ["CREATE FUNCTION %s(p NUMBER) RETURN NUMBER IS %s" % f for f in HC_FUNCTIONS.items()] +
            ["INSERT INTO hc_t VALUES (1, 1.5)", "INSERT INTO hc_tv (id) VALUES (1)", "COMMIT"])
    assert _oracle(["SELECT object_name FROM user_objects WHERE status <> 'VALID' AND object_name LIKE 'HC%'"]) == [[]]
    if READER:
        user = parse(READER, "NONE").user
        _oracle(["GRANT SELECT ON %s TO %s" % (n, user) for n in ("hc_t", "hc_tv", "hc_v", "hc_vok", "hc_vs", "hc_vu", "hc_vg",
                                                                          "hc_s")] +
                ["GRANT EXECUTE ON %s TO %s" % (n, user) for n in list(HC_FUNCTIONS) + ["hc_tab"]])
    eng = connect(parse(estate, "SQLVERIFY_TEST_PG_PASSWORD"))
    for st in ["CREATE TABLE app.hc_ti (id numeric)", "CREATE TABLE app.hc_t (id int PRIMARY KEY, amt numeric(10,2))", "INSERT INTO app.hc_t VALUES (1, 1.5)",
               "CREATE TABLE app.hc_tv (id int PRIMARY KEY, v numeric)", "INSERT INTO app.hc_tv VALUES (1, 1)",
               "CREATE TABLE app.hc_l (who varchar(40))", "CREATE VIEW app.hc_v AS SELECT id, amt FROM app.hc_t",
               "CREATE VIEW app.hc_vok AS SELECT id, amt FROM app.hc_t", "CREATE VIEW app.hc_vu AS SELECT id, amt FROM "
               "app.hc_t", "CREATE VIEW app.hc_vg AS SELECT id, amt FROM app.hc_t", "CREATE VIEW app.hc_vs AS SELECT id, amt "
               "FROM app.hc_t"] + \
            ["CREATE FUNCTION app.%s(p numeric) RETURNS numeric LANGUAGE sql AS 'SELECT p'" % n for n in HC_FUNCTIONS]:
        r = eng.run(st)
        assert r.ok, r.error
    eng.close()
    yield estate
    _hc_drop()


@pytest.mark.parametrize("who", ["owner", "reader"])
def test_nothing_that_writes_is_called_whoever_reads_the_catalog(who: str, hidden: str, tmp_path: os.PathLike) -> None:
    if who == "reader" and not READER:
        pytest.skip("SQLVERIFY_TEST_ORA_READER not set")
    source, env = (ORA, "SQLVERIFY_TEST_ORA_PASSWORD") if who == "owner" else \
        (READER.split("?")[0] + "?schema=" + parse(ORA, "NONE").user.upper(), "SQLVERIFY_TEST_ORA_READER_PASSWORD")
    out = os.path.join(str(tmp_path), "out")
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", source, "--target", hidden, "--source-password-env", env, "--target-password-env",
                     "SQLVERIFY_TEST_PG_PASSWORD", "--only", "^hc_", "--out", out])
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    assert _oracle(["SELECT who FROM hc_l"]) == [[]], "a call or a read wrote on the source"
    assert _oracle(["SELECT last_number FROM user_sequences WHERE sequence_name = 'HC_S'"]) == [[(1,)]]
    objs = {o["name"]: o["verdict"] for o in res["objects"]}
    left = {x["name"]: x["reason"] for x in res["left_out"]}
    seen = {"hc_letters", "hc_calmtype"} if who == "owner" else set()  # the reader does not see the text of HC_GRÖßE, nor HC_TC's body
    assert {n for n in objs if n in HC_FUNCTIONS} == HC_CALLED | seen, (objs, left)
    assert "must not run" in left["hc_vs"] and "must not run" in left["hc_vu"] and ("hc_vg" in objs) == (who == "owner"), left
    states = {t["table"]: t for t in res["rows"]["tables"]}
    assert states["hc_t"]["status"] == "identical" and "must not run" in states["hc_tv"]["note"]
    assert objs["hc_vok"] == "SAME ON n" and "must not run" in left["hc_v"] and code == 0
    word = "autonomous transaction" if who == "owner" else "whose text this account cannot see"
    assert word in left["hc_helper"] and "dynamic SQL" in left["hc_cursor"], left


def _hc_run(who: str, target: str, out: str, *extra: str) -> tuple[set, dict]:
    """The hc_ functions compared, and the reason of each one left out."""
    source, env = (ORA, "SQLVERIFY_TEST_ORA_PASSWORD") if who == "owner" else \
        (READER.split("?")[0] + "?schema=" + parse(ORA, "NONE").user.upper(), "SQLVERIFY_TEST_ORA_READER_PASSWORD")
    cli.main(["--source-is-a-copy", "--target-is-a-copy",
              "--source", source, "--target", target, "--source-password-env", env, "--target-password-env",
              "SQLVERIFY_TEST_PG_PASSWORD", "--only", "^hc_", "--out", out, *extra])
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    return {o["name"] for o in res["objects"]}, {x["name"]: x["reason"] for x in res["left_out"]}


@pytest.mark.skipif(not READER, reason="SQLVERIFY_TEST_ORA_READER not set")
def test_a_body_whose_dependencies_the_account_cannot_see_is_unknown_until_a_grant_shows_them(
        hidden: str, tmp_path: os.PathLike) -> None:
    """ALL_DEPENDENCIES lists nothing of a body to an account with EXECUTE and DEBUG on its type."""
    app, user = parse(ORA, "NONE").user, parse(READER, "NONE").user
    _oracle(["GRANT EXECUTE, DEBUG ON %s TO %s" % (t, user) for t in ("hc_ty", "hc_tc")])
    try:
        objs, left = _hc_run("reader", hidden, os.path.join(str(tmp_path), "a"))
        assert not objs & {"hc_type", "hc_calmtype"} and "DEBUG ANY PROCEDURE ON SCHEMA" in left["hc_calmtype"], left
        _oracle(["GRANT DEBUG ANY PROCEDURE ON SCHEMA %s TO %s" % (app, user)])
        objs, left = _hc_run("reader", hidden, os.path.join(str(tmp_path), "b"))
        assert "hc_calmtype" in objs and "autonomous transaction" in left["hc_type"], (objs, left)
    finally:
        try:
            _oracle(["REVOKE DEBUG ANY PROCEDURE ON SCHEMA %s FROM %s" % (app, user)])
        finally:
            _oracle(["REVOKE EXECUTE, DEBUG ON %s FROM %s" % (t, user) for t in ("hc_ty", "hc_tc")])
    assert _oracle(["SELECT who FROM hc_l"]) == [[]]


def test_a_table_with_an_index_on_a_function_that_writes_is_not_written(hidden: str, tmp_path: os.PathLike) -> None:
    objs, left = _hc_run("owner", hidden, os.path.join(str(tmp_path), "c"), "--compare-effects")
    assert "hc_index" not in objs and "autonomous transaction" in left["hc_index"], left
    assert _oracle(["SELECT who FROM hc_l"]) == [[]]


def test_code_on_a_view_log_and_a_package_named_like_one_of_oracles_do_not_run(hidden: str, tmp_path: os.PathLike) -> None:
    """0.4.2: hc_f writes a table whose materialized view log has a trigger that takes a value of a sequence; hc_g a table
    whose log has none; DBMS_TRANSACTION, DBMS_LOB and DBMS_SESSION of the application write a row that stays."""
    from sqlverify.engines import connect
    own = {"dbms_session": "PROCEDURE reset_package", "dbms_transaction": "FUNCTION local_transaction_id(c BOOLEAN DEFAULT FALSE) "
           "RETURN VARCHAR2", "dbms_lob": "PROCEDURE createtemporary(r IN OUT NOCOPY CLOB, c BOOLEAN)"}
    drop = ["TABLE hc_m PURGE", "TABLE hc_n PURGE", "FUNCTION hc_f", "FUNCTION hc_g", "SEQUENCE hc_q"] + ["PACKAGE " + n for n in own]
    make = ["CREATE TABLE hc_%s (id NUMBER(9) PRIMARY KEY)" % t for t in "mn"] + ["CREATE SEQUENCE hc_q NOCACHE"] + [
        "CREATE MATERIALIZED VIEW LOG ON hc_%s" % t for t in "mn"] + [
        "CREATE TRIGGER hc_lt AFTER INSERT ON mlog$_hc_m DECLARE n NUMBER; BEGIN n := hc_q.NEXTVAL; END;"] + [
        "CREATE FUNCTION hc_%s(p NUMBER) RETURN NUMBER IS BEGIN INSERT INTO hc_%s VALUES (77); RETURN 1; END;" % x for x in (("f", "m"), ("g", "n"))]
    for n, head in own.items():
        make += ["CREATE PACKAGE %s IS %s; END;" % (n, head), "CREATE PACKAGE BODY %s IS %s IS BEGIN hc_log('own package'); %sEND; END;" % (
            n, head, "RETURN 'x'; " if "RETURN" in head else "")]
    eng = connect(parse(hidden, "SQLVERIFY_TEST_PG_PASSWORD"))
    for f, t in ("fm", "gn"):
        for st in ("CREATE TABLE app.hc_%s (id numeric(9) PRIMARY KEY)" % t, "CREATE FUNCTION app.hc_%s(p numeric) RETURNS numeric "
                   "LANGUAGE plpgsql AS 'BEGIN INSERT INTO app.hc_%s VALUES (77); RETURN 1; END'" % (f, t)):
            r = eng.run(st)
            assert r.ok, r.error
    eng.close()
    try:
        _oracle(make)
        objs, left = _hc_run("owner", hidden, os.path.join(str(tmp_path), "d"), "--compare-effects")
        assert _oracle(["SELECT last_number FROM user_sequences WHERE sequence_name = 'HC_Q'", "SELECT who FROM hc_l"]) == [[(1,)], []]
        assert "hc_g" in objs and "hc_f" not in objs and "MLOG$_HC_M" in left["hc_f"], (objs, left)
    finally:
        for x in drop:
            _oracle(["DROP " + x])


LOB_WRITES = {  # each writes into the LOB of the row 1 of hc_lb: by a lock and a writer of Oracle's own, a helper of its own, a JSON type
    "hc_l1": "c CLOB; BEGIN SELECT t INTO c FROM hc_lb WHERE id = 1 FOR UPDATE; DBMS_LOB.WRITEAPPEND(c, 1, 'y'); RETURN 1; END;",
    "hc_l2": "c CLOB; BEGIN UPDATE hc_lb SET n = 2 WHERE id = 1; SELECT t INTO c FROM hc_lb WHERE id = 1; hc_put(c); RETURN 1; END;",
    "hc_l3": "c CLOB; j JSON_OBJECT_T := JSON_OBJECT_T('{\"a\":1}'); BEGIN UPDATE hc_lb SET n = 2 WHERE id = 1 RETURNING t INTO c; j.to_clob(c); RETURN 1; "
             "END;"}
LOB_READS = {  # none does: a copy built and stored, a text read and its row changed
    "hc_l4": "c CLOB; n NUMBER; BEGIN SELECT DBMS_LOB.GETLENGTH(t) INTO n FROM hc_lb WHERE id = 1; UPDATE hc_lb SET n = n + 1 WHERE id = 1; "
             "RETURN 1; END;",
    "hc_l5": "c CLOB; BEGIN DBMS_LOB.CREATETEMPORARY(c, TRUE); FOR i IN 1 .. 3 LOOP c := c || i; END LOOP; INSERT INTO hc_lb VALUES (9, 0, c); "
             "RETURN 1; END;"}


def test_a_routine_that_writes_into_a_tables_lob_is_left_out_and_one_that_reads_it_is_not(hidden: str, tmp_path: os.PathLike) -> None:
    from sqlverify.engines import connect
    look = "SELECT DBMS_LOB.SUBSTR(t, 100) FROM hc_lb WHERE id = 1"
    make = ["CREATE TABLE hc_lb (id NUMBER(9) PRIMARY KEY, n NUMBER(9), t CLOB)", "INSERT INTO hc_lb VALUES (1, 1, 'x')", "COMMIT",
            "CREATE PROCEDURE hc_put(p IN OUT NOCOPY CLOB) IS BEGIN DBMS_LOB.WRITEAPPEND(p, 1, 'z'); END;"] + [
        "CREATE FUNCTION %s RETURN NUMBER IS %s" % f for f in (*LOB_WRITES.items(), *LOB_READS.items())]
    eng = connect(parse(hidden, "SQLVERIFY_TEST_PG_PASSWORD"))
    for st in ["CREATE TABLE app.hc_lb (id numeric(9) PRIMARY KEY, n numeric(9), t text)", "INSERT INTO app.hc_lb VALUES (1, 1, 'x')"] + [
            "CREATE FUNCTION app.%s() RETURNS numeric LANGUAGE plpgsql AS 'BEGIN %s RETURN 1; END'" % f for f in [(n, "") for n in LOB_WRITES] + [
                ("hc_l4", "UPDATE app.hc_lb SET n = n + 1 WHERE id = 1;"), ("hc_l5", "INSERT INTO app.hc_lb VALUES (9, 0, ''123'');")]]:
        r = eng.run(st)
        assert r.ok, r.error
    eng.close()
    try:
        _oracle(make)
        for f in LOB_WRITES:  # by hand each one changes the LOB
            assert _oracle([look, "DECLARE n NUMBER; BEGIN n := %s; END;" % f, look, "ROLLBACK"])[1] != [("x",)], f
        objs, left = _hc_run("owner", hidden, os.path.join(str(tmp_path), "l"), "--compare-effects")
        assert set(LOB_READS) <= objs and not set(LOB_WRITES) & objs, left
        assert all("LOB" in left[f] for f in LOB_WRITES), left
    finally:
        for x in ["TABLE hc_lb PURGE", "PROCEDURE hc_put"] + ["FUNCTION " + f for f in (*LOB_WRITES, *LOB_READS)]:
            _oracle(["DROP " + x])


def test_the_servers_own_routines_that_may_write_into_a_lob_are_the_ones_known(estate: str) -> None:
    """What ALL_ARGUMENTS shows of this server: a LOB that goes in as OUT or IN OUT."""
    from sqlverify.engines import connect
    eng = connect(parse(ORA, "SQLVERIFY_TEST_ORA_PASSWORD"))
    try:
        got = eng.catalog([parse(ORA, "NONE").user.upper()]).supplied
    finally:
        eng.close()
    assert {"append", "close", "converttoblob", "converttoclob", "copy", "erase", "open", "trim", "write", "writeappend"} <= got.lob_out, got.lob_out
    assert not {"getlength", "substr", "instr", "compare"} & got.lob_out and "dbms_lob" not in got.lob_unseen


# ---------------------------------------------------------------- before both sides are stated to be copies

def _asked_on_the_target(target: str) -> tuple:
    """Every scan of a table and every call of a function of the target's application so far, as its server counts."""
    from sqlverify.engines import connect
    eng = connect(parse(target, "SQLVERIFY_TEST_PG_PASSWORD"))
    out = [eng.run(q) for q in ("SELECT relname, seq_scan, COALESCE(idx_scan, 0) FROM pg_stat_user_tables ORDER BY 1",
                                "SELECT funcname, calls FROM pg_stat_user_functions ORDER BY 1")]
    eng.close()
    assert all(r.ok for r in out), out
    return tuple(tuple(tuple(x) for x in r.rows) for r in out)


def test_the_servers_are_asked_for_their_catalogs_only_before_both_are_stated_to_be_copies(
        hidden: str, tmp_path: os.PathLike, monkeypatch: pytest.MonkeyPatch) -> None:
    import oracledb
    from sqlverify.engines import connect
    asked: list[str] = []
    execute = oracledb.Cursor.execute

    def seen(self: oracledb.Cursor, statement: str, *a: object, **k: object) -> object:
        asked.append(re.sub(r"'(?:[^']|'')*'", "''", statement or "").upper())
        return execute(self, statement, *a, **k)
    eng = connect(parse(hidden, "SQLVERIFY_TEST_PG_PASSWORD"))
    assert eng.run("ALTER DATABASE %s SET track_functions = 'all'" % DATABASE).ok
    eng.close()
    before = _asked_on_the_target(hidden)
    base = ["--source", ORA, "--target", hidden, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
            "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--only", "^hc_", "--out", os.path.join(str(tmp_path), "g")]
    monkeypatch.setattr(oracledb.Cursor, "execute", seen)
    names = re.compile(r"(?<![\w$#])\"?HC_")
    for given in ([], ["--source-is-a-copy"], ["--target-is-a-copy"], ["--time-zone", "Europe/Paris", "--verbose"],
                  ["--objects", "views"], ["--objects", "functions", "--source-is-a-copy"]):
        assert cli.main(base + given) == 2
        res = json.load(open(os.path.join(str(tmp_path), "g", "report.json"), encoding="utf-8"))
        assert res["catalogs_only"]["would_compare"] and not res["objects"] and not res["signoff"]["clean"], given
        assert asked and not [q for q in asked if names.search(q)], given
        assert _asked_on_the_target(hidden) == before, given
    for given in (["--compare-effects"], ["--copy-rows", "--source-is-a-copy"], ["--compare-effects", "--target-is-a-copy"]):
        asked.clear()
        assert cli.main(base + given) == 2 and asked == []  # stopped before anything connects
    cli.main(base + ["--source-is-a-copy", "--target-is-a-copy"])
    assert [q for q in asked if names.search(q)] and _asked_on_the_target(hidden) != before  # the witnesses see a run
    monkeypatch.undo()
    assert _oracle(["SELECT who FROM hc_l"]) == [[]]
