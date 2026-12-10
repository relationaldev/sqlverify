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
    code = cli.main(["--source", ORA, "--target", target, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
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
