"""The phase 1 polish round, live, on a small application of its own (tests/fixtures/oracle_polish.sql and its port
tests/fixtures/postgres_polish.sql, every object named px_...). Skipped unless both servers are named, as in
tests/test_packages_live.py: SQLVERIFY_TEST_ORA (a schema used for nothing else; the test drops and creates its px_
objects there, and drops them at the end) with SQLVERIFY_TEST_ORA_PASSWORD, and SQLVERIFY_TEST_PG with
SQLVERIFY_TEST_PG_PASSWORD (a user that may create databases).

Checked: a date Oracle's calendar does not have is never passed and the calendar's cause is named only where it
explains the difference (Q1); a result longer than SQL returns is set aside, not a difference (Q2); a package text with
headers, comments, qualified names and types is read without keyword calls (Q3); no narrowing note between integer
types that hold the same values (Q4); the reason for a SQL collection or object type (Q5); the origin of each call
(Q6); the flag for a difference that only an empty string makes (Q7); the edges of the target's bigint (Q8); the
values of package constants a parameter is compared with (Q9)."""
from __future__ import annotations

import json
import os
import re

import pytest

from sqlverify import cli
from sqlverify.endpoint import parse
from live_names import edges_rule, only_edges_set_aside, pg_database

ORA = os.environ.get("SQLVERIFY_TEST_ORA")
PG = os.environ.get("SQLVERIFY_TEST_PG")
pytestmark = pytest.mark.skipif(not (ORA and PG), reason="SQLVERIFY_TEST_ORA and SQLVERIFY_TEST_PG not both set")
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DATABASE = pg_database("sqlverify_polish")
ORA_OBJECTS = [("PACKAGE", n) for n in ("px_cal", "px_long", "px_kw", "px_types", "px_int", "px_txt", "px_geo")] + \
    [("FUNCTION", "px_heading"), ("TABLE", "px_days"), ("TYPE", "px_num_list"), ("TYPE", "px_point")]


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
            cur.execute("DROP %s %s%s" % (typ, name, {"TABLE": " PURGE", "TYPE": " FORCE"}.get(typ, "")))
        except oracledb.DatabaseError:
            pass  # not there
    con.close()


@pytest.fixture(scope="module")
def estate() -> str:
    """The Oracle objects and the PostgreSQL port; returns the target URL. Removed at the end."""
    from sqlverify.engines import connect
    _drop_oracle()
    text = open(os.path.join(FIX, "oracle_polish.sql"), encoding="utf-8").read()
    _oracle([st for st in ("\n".join(l for l in s.splitlines() if not l.startswith("-- ")).strip()
                           for s in re.split(r"(?m)^/\s*$", text)) if st])
    (bad,) = _oracle(["SELECT object_name, object_type FROM user_objects WHERE status <> 'VALID' AND object_name "
                      "LIKE 'PX\\_%' ESCAPE '\\'"])
    assert bad == [], bad
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    assert eng.run("CREATE DATABASE %s" % DATABASE).ok
    eng.close()
    base = PG.split("?")[0].rsplit("/", 1)[0] + "/" + DATABASE
    eng = connect(parse(base, "SQLVERIFY_TEST_PG_PASSWORD"))
    r = eng.run(open(os.path.join(FIX, "postgres_polish.sql"), encoding="utf-8").read())
    eng.close()
    assert r.ok, r.error
    yield base + "?schema=app"
    _drop_oracle()
    eng = connect(parse(PG, "SQLVERIFY_TEST_PG_PASSWORD"))
    eng.run("DROP DATABASE IF EXISTS %s WITH (FORCE)" % DATABASE)
    eng.close()


@pytest.fixture(scope="module")
def run(estate: str, tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, str]:
    out = os.path.join(str(tmp_path_factory.mktemp("polish")), "out")
    (before,) = _oracle(["SELECT COUNT(*) FROM px_days"])
    code = cli.main(["--source-is-a-copy", "--target-is-a-copy",
                     "--source", ORA, "--target", estate, "--source-password-env", "SQLVERIFY_TEST_ORA_PASSWORD",
                     "--target-password-env", "SQLVERIFY_TEST_PG_PASSWORD", "--copy-rows", "--objects", "functions",
                     "--only", "^px_", "--out", out] + edges_rule(out + "-rule"))
    (after,) = _oracle(["SELECT COUNT(*) FROM px_days"])
    assert code == 1 and before == after == [(2,)]
    res = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    assert res["tables_after_calls"]["changed"] == []
    only_edges_set_aside(res)
    return res, open(os.path.join(out, "report.md"), encoding="utf-8").read()


def _objects(res: dict) -> dict:
    return {o["name"]: o for o in res["objects"]}


def _left(res: dict) -> dict:
    return {x["name"]: x["reason"] for x in res["left_out"]}


def test_q1_a_day_oracle_does_not_have_is_not_passed_and_the_calendar_cause_is_named_only_where_it_explains(
        run: tuple) -> None:
    res, _ = run
    objs = _objects(res)
    day = objs["px_cal.day_of"]
    assert day["verdict"] == "NO DIFFERENCE IN n CALLS", day["reason"]
    (unfit,) = [c for c in day["calls"] if c["outcome"] == "not_fit"]
    assert unfit["values"] == ["TS:1582-10-10 00:00:00"] and unfit["not_fit"][0]["side"] == "source"
    assert "is read as 1582-10-15 00:00:00" in unfit["not_fit"][0]["why"] and "narrowed" not in day
    days = objs["px_cal.days_to_2000"]
    assert days["verdict"] == "DIFFERENT" and [c["id"] for c in days["causes"]] == [
        "oracle-julian-calendar-before-1582"]
    assert all(c["values"][0] < "TS:1582-10-05" for c in days["calls"] if c["outcome"] == "differs")
    (n,) = days["narrowed"]  # the port's date keeps no time of day
    assert n["side"] == "target" and n["cannot_pass"] == ["a time of day (it keeps the day only)"]
    month = objs["px_cal.month_of"]
    assert month["verdict"] == "DIFFERENT" and not month.get("causes")


def test_q2_a_result_longer_than_sql_returns_is_set_aside(run: tuple) -> None:
    """Phase 3 (item 7) removed the 4000-byte limit: a call whose source failed at the RETURN because its result is
    longer than SQL returns is made again from PL/SQL, where up to 32767 bytes come back, and compared. Before phase 3
    these calls were set aside (too_long) and px_long.always_long was CANNOT TELL."""
    res, md = run
    objs = _objects(res)
    lt = objs["px_long.long_text"]
    assert lt["verdict"] == "NO DIFFERENCE IN n CALLS", lt["reason"]
    assert "too_long" not in lt["outcomes"] and sum(c.get("through_plsql") == "source" for c in lt["calls"]) >= 2
    al = objs["px_long.always_long"]
    assert al["verdict"] == "NO DIFFERENCE IN n CALLS" and "too_long" not in al["outcomes"], al["reason"]
    sb = objs["px_long.small_buf"]  # an overflow inside the function, at an assignment: a real error on one side
    assert sb["verdict"] == "ERROR ON ONE SIDE" and "too_long" not in sb["outcomes"]
    assert res["summary"]["calls_set_aside_too_long"] == 0
    assert "Calls set aside, not compared, because one side's result is longer than its SQL returns" not in md


def test_q3_a_package_text_with_headers_comments_and_types_gives_no_keyword_calls(run: tuple) -> None:
    res, _ = run
    objs, left = _objects(res), _left(res)
    for name in ("px_kw.pure_a", "px_kw.pure_b", "px_kw.pure_c"):
        assert objs[name]["verdict"] == "NO DIFFERENCE IN n CALLS", objs[name]["reason"]
    assert left["px_kw.writes"] == "changes data: source: INSERT"


def test_q4_q8_integer_types(run: tuple) -> None:
    res, _ = run
    objs = _objects(res)
    half = objs["px_int.half_up"]  # PLS_INTEGER and integer hold the same whole numbers
    assert half["verdict"] == "NO DIFFERENCE IN n CALLS" and half["outcomes"]["not_fit"] > 0
    assert "narrowed" not in half and "px_int.half_up" not in {x["function"] for x in res["narrowed_parameters"]}
    nxt = objs["px_int.next_of"]  # the largest bigint overflows p_n + 1 on the port
    assert nxt["verdict"] == "ERROR ON ONE SIDE"
    (err,) = [c for c in nxt["calls"] if c["outcome"] == "error_target"]
    assert err["values"] == [{"dec": "9223372036854775807"}] and "bigint out of range" in err["target"]["error"]
    assert [c["outcome"] for c in nxt["calls"] if c["values"] == [{"dec": "-9223372036854775808"}]] == ["same"]


def test_q5_sql_types_are_named_as_such(run: tuple) -> None:
    left = _left(run[0])
    assert left["px_types.list_count"].startswith("a collection, not one value: PX_NUM_LIST is a SQL collection type "
                                                  "created with CREATE TYPE (parameter p_list")
    assert left["px_types.make_list"].startswith("a collection, not one value: PX_NUM_LIST")
    assert left["px_types.point_x"].startswith("an object, not one value: PX_POINT is a SQL object type")
    assert left["px_types.tab_count"].startswith("a PL/SQL-only type: a collection declared in a package")


def test_q6_q7_origins_and_empty_strings(run: tuple) -> None:
    res, md = run
    objs = _objects(res)
    month = objs["px_cal.month_of"]
    assert "from the data at midnight or another time of day" in month["reason"]
    assert "values the verifier chose" not in md
    for c in month["calls"]:
        assert c["values_from"] in ("from the data", "from the data at midnight or another time of day",
                                    "built around a literal of the function's text", "a fixed value of the tool")
    midnight = [c for c in month["calls"] if c["values_from"] == "from the data at midnight or another time of day"]
    assert midnight and all(c["values"][0] in ("TS:2021-03-04 00:00:00",) for c in midnight)
    nm = objs["px_txt.null_mark"]
    assert nm["verdict"] == "DIFFERENT" and nm["differs_only_with_empty_string"] is True
    assert "which the source reads as NULL" in nm["reason"]
    assert not objs["px_txt.first_char"].get("differs_only_with_empty_string")
    assert res["summary"]["differ_only_with_empty_string"] == 1
    assert "in the calls made, only calls that pass an empty string differ" in nm["reason"]
    assert "Functions that differ where, in the calls made, only calls that pass an empty string differ" in md and \
        "**1**" in md


def test_q9_a_parameter_compared_with_package_constants_is_given_their_values(run: tuple) -> None:
    res, _ = run
    objs = _objects(res)
    b = objs["px_geo.bearing"]
    assert b["verdict"] == "ERROR ON ONE SIDE", b["reason"]
    errs = [c for c in b["calls"] if c["outcome"] == "error_target"]
    assert {c["values"][0] for c in errs} == {"W", "S"}  # the values of the two constants, and only those
    assert all(c["values"][1] == {"dec": "-9223372036854775808"} for c in errs)
    assert {c["values_from"] for c in errs} == {"a fixed value of the tool"}  # the bigint edge is the tool's
    h = objs["px_heading"]  # a standalone function naming PX_GEO.G_DIR_WEST
    differ = {c["values"][0]: c["values_from"] for c in h["calls"] if c["outcome"] == "differs"}
    # 'W' from the source's constant, 'w' from the literal of the port's text: both differ, nothing else
    assert h["verdict"] == "DIFFERENT" and differ == {"W": "built around a literal of the function's text",
                                                      "w": "built around a literal of the function's text"}
